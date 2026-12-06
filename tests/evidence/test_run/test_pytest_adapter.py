"""Exercise the protected runner with real pytest and the built-in validator."""

import contextlib
import io
import json
import os
import sys
import tempfile
import unittest
from functools import cache
from importlib.metadata import PackageNotFoundError, version
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from delivery_assurance.evidence.test_run.gateways.pytest_runner import PytestWorkerRunner
from delivery_assurance.evidence.test_run.gateways.pytest_worker import (
    TestObservation,
    toolchain_digest,
)
from delivery_assurance.evidence.test_run.test_run_cli import test_run_cli_main as main
from delivery_assurance.evidence.test_run.test_run_service import (
    EVIDENCE_DIR,
    EvidenceRun,
    PytestResult,
    Runner,
    harness_digest,
    observe_test,
    produce,
)
from delivery_assurance.evidence.test_run.test_run_validator import pytest_evidence
from delivery_assurance.platform.digests import file_digest
from delivery_assurance.platform.documents import RESULTS_FILE, GateError
from delivery_assurance.traceability.criterion.criterion_service import TestSelection

NODE = "tests/test_importer.py::test_importer"
IDENT = "CRITEVAL-IMPORTER_SC1"
approved_toolchain = cache(toolchain_digest)

MARKED = '@pytest.mark.criterion("importer.SC1")\ndef test_importer():\n'
try:
    PYTEST_VERSION = version("pytest")
except PackageNotFoundError:
    PYTEST_VERSION = ""


@unittest.skipUnless(PYTEST_VERSION, "install the project's dev group")
class PytestHarnessCase(unittest.TestCase):
    """An approved checkout with one criterion, a runner spec and an artifact."""

    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.test_runner = PytestWorkerRunner()
        docs = self.root / "docs" / "goals"
        docs.mkdir(parents=True)
        (docs / "importer.md").write_text(
            "## Success criteria\n\n- **[importer.SC1]** Rejected rows are atomic.\n"
        )
        self.test = self.root / NODE.partition("::")[0]
        self.test.parent.mkdir()
        self.config = self.root / "pytest.ini"
        self.config.write_text("[pytest]\nmarkers =\n    criterion(id): assurance criterion\n")
        self.artifact = self.root / "app"
        self.artifact.write_text("test artifact")
        self.spec = self.root / "runner.json"
        self.specification = {
            "python": sys.executable,
            "python_digest": file_digest(Path(sys.executable)),
            "config": self.config.name,
            "configuration_digest": file_digest(self.config),
            "pytest_version": PYTEST_VERSION,
            "toolchain_digest": approved_toolchain(),
            "harness_inputs": ["tests"],
            "harness_digest": harness_digest(self.root, ("tests",)),
        }
        self.spec.write_text(json.dumps(self.specification))
        self.output = self.root / "evidence"

    def approve_harness(self):
        self.specification["harness_digest"] = harness_digest(self.root, ("tests",))
        self.spec.write_text(json.dumps(self.specification))

    def run_evaluation(self, candidate=None, *, provenance=None, timeout=10, approve=True, runs=1):
        if approve:
            self.approve_harness()
        run = EvidenceRun(
            self.root,
            TestSelection("importer.SC1", NODE),
            self.artifact,
            candidate or file_digest(self.artifact),
            "test-runner",
            self.output,
            timeout,
            provenance,
            runs=runs,
        )
        return produce(run, Runner.load(self.spec), self.test_runner)


class PytestEvidenceTests(PytestHarnessCase):
    def test_fixture_change_requires_new_runner_approval(self):
        self.test.write_text("import pytest\n" + MARKED + "    pass\n")
        fixture = self.test.parent / "conftest.py"
        fixture.write_text("# approved fixture\n")
        self.approve_harness()
        fixture.write_text("# changed fixture\n")
        with self.assertRaisesRegex(GateError, "harness differs"):
            self.run_evaluation(approve=False)

    def test_harness_change_during_run_discards_result(self):
        self.test.write_text("import pytest\n" + MARKED + "    pass\n")
        helper = self.test.parent / "helper.py"
        helper.write_text("# approved\n")

        def mutate(*_args):
            helper.write_text("# changed during execution\n")
            return PytestResult("pass")

        self.test_runner = mutate
        with self.assertRaisesRegex(GateError, "harness changed during verification"):
            self.run_evaluation()

    def test_parent_conftest_must_be_in_approved_harness(self):
        self.test.write_text("import pytest\n" + MARKED + "    pass\n")
        (self.root / "conftest.py").write_text("# undeclared parent fixture\n")
        with self.assertRaisesRegex(GateError, "outside the approved inputs"):
            self.run_evaluation()

    def test_wrong_code_digest_blocks_same_pytest_version(self):
        self.test.write_text("import pytest\n" + MARKED + "    pass\n")
        self.specification["toolchain_digest"] = "sha256:" + "0" * 64
        directory = self.run_evaluation()
        self.assertIn("toolchain differs", (directory / "pytest.log").read_text())
        self.assertEqual(
            json.loads((directory / f"{IDENT}.json").read_text())["outcome"], "incomplete"
        )

    def test_exact_pytest_case_outcomes(self):
        for definition, expected in (
            (MARKED + "    pass\n", "pass"),
            (MARKED + "    assert False\n", "fail"),
            ('@pytest.mark.skip(reason="unavailable")\n' + MARKED + "    pass\n", "skipped"),
            (MARKED + '    raise RuntimeError("no database")\n', "incomplete"),
            (
                '@pytest.mark.xfail(reason="known fault")\n' + MARKED + "    assert False\n",
                "skipped",
            ),
        ):
            with self.subTest(expected=expected, definition=definition):
                self.test.write_text("import pytest\n" + definition)
                directory = self.run_evaluation()
                receipt = json.loads((directory / f"{IDENT}.json").read_text())
                self.assertEqual(receipt["outcome"], expected)
                self.assertEqual(receipt["artifact"], file_digest(self.artifact))
                self.assertEqual(
                    receipt["runs"][0]["log_digest"], file_digest(directory / "pytest.log")
                )
                self.assertEqual(receipt["verification"], {"kind": "test", "test": NODE})

    def test_pytest_deselection_cannot_pass(self):
        self.test.write_text("import pytest\n" + MARKED + "    pass\n")
        self.config.write_text(self.config.read_text() + "addopts = -k never_selected\n")
        self.specification["configuration_digest"] = file_digest(self.config)
        self.spec.write_text(json.dumps(self.specification))
        directory = self.run_evaluation()
        receipt = json.loads((directory / f"{IDENT}.json").read_text())
        self.assertEqual(receipt["outcome"], "incomplete")
        self.assertIn("deselected", receipt["detail"])

    def test_class_and_parameterized_case_use_the_exact_pytest_id(self):
        self.test.write_text(
            "import pytest\n"
            "class TestImporter:\n"
            '    @pytest.mark.criterion("importer.SC1")\n'
            '    @pytest.mark.parametrize("amount", [1, 2])\n'
            "    def test_importer(self, amount):\n"
            "        assert amount == 1\n"
        )
        test = "tests/test_importer.py::TestImporter::test_importer[1]"
        run = EvidenceRun(
            self.root,
            TestSelection("importer.SC1", test),
            self.artifact,
            file_digest(self.artifact),
            "test-runner",
            self.output,
            10,
            None,
        )
        self.approve_harness()
        directory = produce(run, Runner.load(self.spec), PytestWorkerRunner())
        receipt = json.loads((directory / f"{IDENT}.json").read_text())
        self.assertEqual(receipt["outcome"], "pass")
        self.assertEqual(receipt["verification"]["test"], test)

    def test_checks_artifact_provenance_and_runner_pins(self):
        self.test.write_text("import pytest\n" + MARKED + "    pass\n")
        with self.assertRaisesRegex(GateError, "artifact digest"):
            self.run_evaluation("sha256:" + "0" * 64)
        provenance = self.root / "trusted-build.json"
        source = "a" * 40
        provenance.write_text(
            json.dumps({"source": source, "artifact": file_digest(self.artifact)})
        )
        directory = self.run_evaluation(source, provenance=provenance)
        self.assertEqual(json.loads((directory / f"{IDENT}.json").read_text())["candidate"], source)
        with self.assertRaisesRegex(GateError, "does not match"):
            self.run_evaluation("b" * 40, provenance=provenance)
        self.config.write_text(self.config.read_text() + "\n# edit\n")
        with self.assertRaisesRegex(GateError, "configuration differs"):
            self.run_evaluation()
        self.specification["python_digest"] = "sha256:" + "0" * 64
        self.spec.write_text(json.dumps(self.specification))
        with self.assertRaisesRegex(GateError, "Python digest differs"):
            self.run_evaluation()

    def test_validator_detects_tampered_log_and_wrong_test(self):
        self.test.write_text("import pytest\n" + MARKED + "    pass\n")
        directory = self.run_evaluation()
        result = self.root / "results.jsonl"
        with patch.dict(os.environ, {EVIDENCE_DIR: str(directory), RESULTS_FILE: str(result)}):
            score, issues = pytest_evidence({"id": IDENT, "tests": [NODE]})
            self.assertEqual((score, issues), (1.0, []))
            self.assertEqual(json.loads(result.read_text())["outcome"], "pass")
            score, issues = pytest_evidence({"id": IDENT, "tests": ["other"]})
            self.assertEqual(score, 0)
            self.assertIn("wrong test identity", str(issues[0]))
            (directory / "pytest.log").write_text("changed")
            score, issues = pytest_evidence({"id": IDENT, "tests": [NODE]})
            self.assertEqual(score, 0)
            self.assertIn("log digest", str(issues[0]))

    def test_validator_reads_one_run_per_evaluation_from_the_output_parent(self):
        self.test.write_text("import pytest\n" + MARKED + "    pass\n")
        self.run_evaluation()
        with patch.dict(os.environ, {EVIDENCE_DIR: str(self.output)}):
            self.assertEqual(pytest_evidence({"id": IDENT, "tests": [NODE]}), (1.0, []))
            score, issues = pytest_evidence({"id": "CRITEVAL-OTHER_SC1", "tests": [NODE]})
            self.assertEqual(score, 0)
            self.assertIn("holds no pytest evidence", str(issues[0]))
            self.run_evaluation()
            score, issues = pytest_evidence({"id": IDENT, "tests": [NODE]})
            self.assertEqual(score, 0)
            self.assertIn("holds 2 pytest runs", str(issues[0]))

    def test_worker_requires_one_complete_pytest_call(self):
        for statuses, exit_code, assertion, expected in (
            (("passed", "passed", "passed"), 0, False, "pass"),
            (("passed", "failed", "passed"), 1, True, "fail"),
            (("passed", "failed", "passed"), 1, False, "incomplete"),
            (("passed", "passed", "failed"), 1, False, "incomplete"),
            (("skipped", "passed", "passed"), 0, False, "skipped"),
        ):
            with self.subTest(statuses=statuses, assertion=assertion):
                observation = TestObservation(NODE)
                item = SimpleNamespace(nodeid=NODE)
                excinfo = SimpleNamespace(
                    errisinstance=lambda _, is_assertion=assertion: is_assertion
                )
                observation.pytest_runtest_makereport(
                    item, SimpleNamespace(when="call", excinfo=excinfo)
                )
                for phase, outcome in zip(("setup", "call", "teardown"), statuses, strict=True):
                    observation.pytest_runtest_logreport(
                        SimpleNamespace(nodeid=NODE, when=phase, outcome=outcome)
                    )
                self.assertEqual(observation.evaluate(exit_code)[0], expected)
        observation = TestObservation(NODE)
        observation.pytest_deselected([SimpleNamespace(nodeid=NODE)])
        self.assertIn("deselected", observation.evaluate(5)[1])

    def test_runner_cli_produces_a_fresh_evidence_directory(self):
        self.test.write_text("import pytest\n" + MARKED + "    pass\n")
        command = [
            "--root",
            str(self.root),
            "--runner",
            str(self.spec),
            "--artifact",
            str(self.artifact),
            "--candidate",
            file_digest(self.artifact),
            "--environment",
            "test-runner",
            "--criterion",
            "importer.SC1",
            "--test",
            NODE,
            "--output",
            str(self.output),
        ]
        self.approve_harness()
        stdout, stderr = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(stdout), contextlib.redirect_stderr(stderr):
            self.assertEqual(main(command), 0)
            self.assertTrue((Path(stdout.getvalue().strip()) / f"{IDENT}.json").is_file())
            command[command.index("--candidate") + 1] = "wrong"
            self.assertEqual(main(command), 2)
            self.assertIn("artifact digest", stderr.getvalue())

    def init_runner(self, *extra):
        stdout, stderr = io.StringIO(), io.StringIO()
        command = [
            "init",
            "--root",
            str(self.root),
            "--output",
            str(self.spec),
            "--config",
            str(self.config),
            "--harness",
            "tests",
            *extra,
        ]
        with contextlib.redirect_stdout(stdout), contextlib.redirect_stderr(stderr):
            status = main(command)
        return status, stdout.getvalue().strip(), stderr.getvalue()

    def test_init_writes_a_loadable_spec_that_produces_evidence(self):
        self.test.write_text("import pytest\n" + MARKED + "    pass\n")
        self.spec.unlink()
        status, digest, stderr = self.init_runner()
        self.assertEqual(status, 0, stderr)
        self.assertEqual(digest, file_digest(self.spec))
        written = json.loads(self.spec.read_text())
        expected = {**self.specification, "harness_digest": harness_digest(self.root, ("tests",))}
        self.assertEqual(written["python"], str(Path(sys.executable).absolute()))
        self.assertEqual(
            {k: v for k, v in written.items() if k != "python"},
            {k: v for k, v in expected.items() if k != "python"},
        )
        directory = self.run_evaluation(approve=False)
        self.assertEqual(json.loads((directory / f"{IDENT}.json").read_text())["outcome"], "pass")

    def test_init_refuses_to_overwrite_and_reports_probe_failures(self):
        status, _, stderr = self.init_runner()
        self.assertEqual(status, 2)
        self.assertIn("refusing to overwrite", stderr)
        self.spec.unlink()
        fake = self.root / "python"
        fake.write_text("#!/bin/sh\nexit 3\n")
        fake.chmod(0o700)
        status, _, stderr = self.init_runner("--python", str(fake))
        self.assertEqual(status, 2)
        self.assertIn("exited 3", stderr)
        self.assertFalse(self.spec.exists())

    def test_noncompleted_worker_results_stay_incomplete(self):
        self.test.write_text("import time\nimport pytest\n" + MARKED + "    time.sleep(20)\n")
        directory = self.run_evaluation(timeout=1)
        receipt_path = directory / f"{IDENT}.json"
        receipt = json.loads(receipt_path.read_text())
        self.assertEqual(receipt["outcome"], "incomplete")
        self.assertIn("execution incomplete", (directory / "pytest.log").read_text())
        with patch.dict(os.environ, {EVIDENCE_DIR: str(directory)}):
            self.assertEqual(pytest_evidence({"id": IDENT, "tests": [NODE]}), (0.0, []))
        self.specification["pytest_version"] = "unknown"
        self.spec.write_text(json.dumps(self.specification))
        directory = self.run_evaluation()
        self.assertEqual(
            json.loads((directory / f"{IDENT}.json").read_text())["outcome"], "incomplete"
        )

    def test_malformed_runner_or_observation_is_rejected(self):
        self.spec.write_text("{}")
        with self.assertRaisesRegex(GateError, "invalid protected runner"):
            Runner.load(self.spec)
        self.specification["pytest_version"] = None
        self.spec.write_text(json.dumps(self.specification))
        with self.assertRaisesRegex(GateError, "nonempty strings"):
            Runner.load(self.spec)
        report = self.root / "pytest.json"
        report.write_text(json.dumps({"test": "other", "outcome": "pass"}))
        with self.assertRaisesRegex(GateError, "selected test"):
            observe_test(report, NODE)
        report.write_text(json.dumps({"test": NODE, "outcome": "maybe"}))
        with self.assertRaisesRegex(GateError, "invalid outcome"):
            observe_test(report, NODE)
