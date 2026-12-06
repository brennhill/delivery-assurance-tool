"""Run one pytest evaluation several times and validate every recorded run (dat-prd.7)."""

import contextlib
import io
import json
import os
import shutil
from pathlib import Path
from unittest.mock import patch

from delivery_assurance.evidence.test_run.test_run_cli import test_run_cli_main as main
from delivery_assurance.evidence.test_run.test_run_service import (
    EVIDENCE_DIR,
    EvidenceRun,
    PytestResult,
    Runner,
    produce,
)
from delivery_assurance.evidence.test_run.test_run_validator import pytest_evidence
from delivery_assurance.gating.policy.policy_domain import MAX_RUNS
from delivery_assurance.platform.digests import file_digest
from delivery_assurance.platform.documents import RESULTS_FILE, GateError
from delivery_assurance.traceability.criterion.criterion_service import TestSelection
from tests.evidence.test_run.test_pytest_adapter import IDENT, MARKED, NODE, PytestHarnessCase


def stub_run(_run, _runner, directory):
    (directory / "pytest.log").write_text("stub run\n")
    return PytestResult("incomplete", "stub run")


class RepeatedRunTests(PytestHarnessCase):
    def receipt(self, directory):
        return json.loads((directory / f"{IDENT}.json").read_text())

    def validate(self, directory, results=None):
        environment = {EVIDENCE_DIR: str(directory)}
        if results is not None:
            environment[RESULTS_FILE] = str(results)
        with patch.dict(os.environ, environment):
            return pytest_evidence({"id": IDENT, "tests": [NODE]})

    def write_flaky_test(self):
        counter = self.root / "counter"
        self.test.write_text(
            "from pathlib import Path\nimport pytest\n"
            + MARKED
            + f"    counter = Path({str(counter)!r})\n"
            "    number = int(counter.read_text()) if counter.exists() else 0\n"
            "    counter.write_text(str(number + 1))\n"
            "    assert number % 2 == 0\n"
        )

    def test_every_run_passing_is_a_pass_with_each_run_recorded(self):
        self.test.write_text("import pytest\n" + MARKED + "    pass\n")
        directory = self.run_evaluation(runs=3)
        receipt = self.receipt(directory)
        self.assertEqual((receipt["outcome"], receipt["run_count"]), ("pass", 3))
        self.assertEqual([run["outcome"] for run in receipt["runs"]], ["pass"] * 3)
        for number, run in enumerate(receipt["runs"], 1):
            self.assertEqual(run["log_digest"], file_digest(directory / f"run-{number}/pytest.log"))
        results = self.root / "results.jsonl"
        self.assertEqual(self.validate(directory, results), (1.0, []))
        self.assertEqual(json.loads(results.read_text())["run_count"], 3)

    def test_every_run_failing_is_a_verified_contradiction(self):
        self.test.write_text("import pytest\n" + MARKED + "    assert False\n")
        directory = self.run_evaluation(runs=2)
        self.assertEqual(self.receipt(directory)["outcome"], "fail")
        self.assertEqual(self.validate(directory), (0.0, []))

    def test_alternating_test_is_flaky_and_incomplete(self):
        self.write_flaky_test()
        directory = self.run_evaluation(runs=3)
        receipt = self.receipt(directory)
        self.assertEqual([run["outcome"] for run in receipt["runs"]], ["pass", "fail", "pass"])
        self.assertEqual(receipt["outcome"], "incomplete")
        self.assertEqual(receipt["detail"], "flaky: 2 of 3 runs passed")
        self.assertEqual(self.validate(directory), (0.0, []))

    def test_single_run_hides_the_flake_that_repeated_runs_expose(self):
        self.write_flaky_test()
        self.assertEqual(self.receipt(self.run_evaluation())["outcome"], "pass")

    def test_skipped_run_makes_repeated_runs_incomplete(self):
        self.test.write_text(
            'import pytest\n@pytest.mark.skip(reason="x")\n' + MARKED + "    pass\n"
        )
        receipt = self.receipt(self.run_evaluation(runs=2))
        self.assertEqual(receipt["outcome"], "incomplete")
        self.assertIn("run 1 skipped", receipt["detail"])

    def test_run_count_boundaries(self):
        self.test.write_text("import pytest\n" + MARKED + "    pass\n")
        self.test_runner = stub_run
        receipt = self.receipt(self.run_evaluation(runs=MAX_RUNS))
        self.assertEqual(len(receipt["runs"]), MAX_RUNS)
        for runs in (0, MAX_RUNS + 1, True):
            with self.subTest(runs=runs), self.assertRaisesRegex(GateError, "pytest runs"):
                self.run_evaluation(runs=runs)

    def tamper(self, directory, change):
        path = directory / f"{IDENT}.json"
        receipt = json.loads(path.read_text())
        change(receipt)
        path.write_text(json.dumps(receipt))

    def test_validator_rejects_missing_or_inconsistent_run_data(self):
        self.write_flaky_test()
        cases = {
            "missing or inconsistent run data": (
                lambda r: r.pop("runs"),
                lambda r: r.pop("run_count"),
                lambda r: r.update(run_count=2),
                lambda r: r.update(run_count=True),
                lambda r: r["runs"][0].update(extra=1),
                lambda r: r["runs"][0].update(outcome="maybe"),
                lambda r: r["runs"][0].update(detail=3),
            ),
            "disagrees with its recorded runs": (
                lambda r: r.update(outcome="pass", detail=None),
                lambda r: r.update(detail="flaky: 3 of 3 runs passed"),
            ),
            "observation outcome disagrees": (lambda r: r["runs"][1].update(outcome="pass"),),
        }
        produced = self.run_evaluation(runs=3)
        self.assertEqual(self.validate(produced), (0.0, []))
        copies = 0
        for message, changes in cases.items():
            for change in changes:
                with self.subTest(message=message, change=change):
                    copies += 1
                    directory = shutil.copytree(produced, self.root / f"copy-{copies}")
                    self.tamper(directory, change)
                    score, issues = self.validate(directory)
                    self.assertEqual(score, 0.0)
                    self.assertIn(message, str(issues[0]))

    def test_validator_checks_the_log_of_every_run(self):
        self.test.write_text("import pytest\n" + MARKED + "    pass\n")
        directory = self.run_evaluation(runs=2)
        self.assertEqual(self.validate(directory), (1.0, []))
        (directory / "run-2" / "pytest.log").write_text("changed")
        score, issues = self.validate(directory)
        self.assertEqual(score, 0.0)
        self.assertIn("log digest", str(issues[0]))

    def command(self, *extra):
        return [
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
            *extra,
        ]

    def test_cli_runs_flag(self):
        self.test.write_text("import pytest\n" + MARKED + "    pass\n")
        self.approve_harness()
        stdout, stderr = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(stdout), contextlib.redirect_stderr(stderr):
            self.assertEqual(main(self.command("--runs", "2")), 0)
            for invalid in ("0", "21", "two"):
                with self.subTest(invalid=invalid), self.assertRaises(SystemExit) as raised:
                    main(self.command("--runs", invalid))
                self.assertEqual(raised.exception.code, 2)
        self.assertIn("--runs", stderr.getvalue())
        directory = Path(stdout.getvalue().strip())
        self.assertEqual(self.receipt(directory)["run_count"], 2)

    def test_harness_change_between_runs_discards_the_result(self):
        self.test.write_text("import pytest\n" + MARKED + "    pass\n")
        helper = self.test.parent / "helper.py"
        helper.write_text("# approved\n")
        calls = []
        mutating_run = 2

        def mutate_on_second_run(_run, _runner, directory):
            calls.append(directory)
            (directory / "pytest.log").write_text("")
            if len(calls) == mutating_run:
                helper.write_text("# changed between runs\n")
            return PytestResult("pass")

        self.test_runner = mutate_on_second_run
        with self.assertRaisesRegex(GateError, "harness changed during verification"):
            self.run_evaluation(runs=3)
        self.assertEqual(len(calls), mutating_run)

    def test_obligation_selection_needs_a_test_file(self):
        self.approve_harness()
        run = EvidenceRun(
            self.root,
            TestSelection("OBL-1", "tests/missing.py::test_x"),
            self.artifact,
            file_digest(self.artifact),
            "test-runner",
            self.output,
            10,
            None,
            obligation_fingerprint="sha256:" + "a" * 64,
        )
        with self.assertRaisesRegex(GateError, "names no pytest test file"):
            produce(run, Runner.load(self.spec), stub_run)
