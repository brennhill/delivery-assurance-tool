"""Produce evidence for every pytest evaluation a decision requires with --all (dat-prd.4)."""

import contextlib
import io
import json
import os
from pathlib import Path
from unittest.mock import patch

from delivery_assurance.evidence.test_run.test_run_cli import test_run_cli_main as main
from delivery_assurance.evidence.test_run.test_run_service import (
    EVIDENCE_DIR,
    plan_pytest_evaluations,
)
from delivery_assurance.evidence.test_run.test_run_validator import pytest_evidence
from delivery_assurance.gating.policy.policy_domain import obligation_fingerprint
from delivery_assurance.platform.digests import file_digest
from delivery_assurance.traceability.criterion.criterion_service import (
    Config,
    TestSelection,
    criterion_fingerprint,
    scan,
    select_test,
)
from tests.evidence.test_run.test_pytest_adapter import IDENT, MARKED, NODE, PytestHarnessCase

DIGEST = "sha256:" + "a" * 64
OTHER = "tests/test_other.py::test_other"


def obligation(test=None):
    definition = {
        "property": "importer@1",
        "assumptions": [],
        "subject": "importer-impl@1",
        "verifier": "pytest@9",
        "configuration": DIGEST,
        "evaluation": DIGEST,
    }
    if test is not None:
        definition["verification"] = {"kind": "test", "test": test}
    return definition


class DecisionEvidenceTests(PytestHarnessCase):
    def setUp(self):
        super().setUp()
        self.test.write_text("import pytest\n" + MARKED + "    pass\n")
        (self.root / OTHER.partition("::")[0]).write_text("def test_other():\n    pass\n")
        self.policy = self.root / "policy.json"
        self.approve_harness()

    def write_policy(self, version, entries, **extra):
        self.policy.write_text(
            json.dumps({"version": version, "decisions": {"merge": entries}, **extra})
        )

    def produce_all(self, *extra):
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
            "--output",
            str(self.output),
            *extra,
        ]
        stdout, stderr = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(stdout), contextlib.redirect_stderr(stderr):
            try:
                status = main(command)
            except SystemExit as exit_:
                status = exit_.code
        return status, stdout.getvalue().splitlines(), stderr.getvalue()

    def all_mode(self, *extra):
        return self.produce_all(
            "--all", "--policy", str(self.policy), "--decision", "merge", *extra
        )

    def validate(self, ident, test):
        with patch.dict(os.environ, {EVIDENCE_DIR: str(self.output)}):
            return pytest_evidence({"id": ident, "tests": [test]})

    def test_generated_criterion_evaluation_is_produced_and_others_are_left_out(self):
        self.write_policy(1, {IDENT: DIGEST, "EVAL-001": DIGEST})
        status, directories, stderr = self.all_mode()
        self.assertEqual(status, 0, stderr)
        (directory,) = directories
        receipt = json.loads((Path(directory) / f"{IDENT}.json").read_text())
        self.assertEqual(receipt["verification"]["test"], NODE)
        self.assertEqual(self.validate(IDENT, NODE), (1.0, []))

    def test_obligations_each_get_one_run_in_the_shared_output(self):
        self.write_policy(
            2,
            {"OBL-1": obligation(NODE), "OBL-2": obligation(OTHER), "OBL-3": obligation()},
            runs={"OBL-2": 2},
        )
        status, directories, stderr = self.all_mode()
        self.assertEqual(status, 0, stderr)
        self.assertEqual(len(directories), 2)
        self.assertEqual({Path(d).parent for d in directories}, {self.output.resolve()})
        receipt = json.loads((Path(directories[0]) / "OBL-1.json").read_text())
        self.assertEqual(receipt["fingerprint"], obligation_fingerprint("OBL-1", obligation(NODE)))
        self.assertIsNone(receipt["property_digest"])
        other = json.loads((Path(directories[1]) / "OBL-2.json").read_text())
        self.assertEqual(other["run_count"], 2)
        self.assertEqual(self.validate("OBL-1", NODE), (1.0, []))
        self.assertEqual(self.validate("OBL-2", OTHER), (1.0, []))

    def test_unmappable_entries_are_reported_after_the_rest_are_produced(self):
        self.write_policy(
            2,
            {
                "CRITEVAL-UNKNOWN_SC9": obligation(),
                "OBL-1": obligation(NODE),
                "OBL-MISSING": obligation("tests/test_missing.py::test_missing"),
            },
        )
        status, directories, stderr = self.all_mode()
        self.assertEqual(status, 2)
        self.assertEqual(len(directories), 1)
        self.assertIn(
            "CRITEVAL-UNKNOWN_SC9 incomplete - version 2 obligation declares no test verification",
            stderr,
        )
        self.assertIn("OBL-MISSING incomplete - OBL-MISSING names no pytest test file", stderr)
        self.write_policy(1, {"CRITEVAL-UNKNOWN_SC9": DIGEST})
        status, directories, stderr = self.all_mode()
        self.assertEqual((status, directories), (2, []))
        self.assertIn("0 criteria generate this evaluation", stderr)

    def test_a_production_failure_does_not_stop_later_evaluations(self):
        outside = self.root / "outside" / "test_outside.py"
        outside.parent.mkdir()
        outside.write_text("def test_outside():\n    pass\n")
        self.write_policy(
            2,
            {
                "OBL-A": obligation("outside/test_outside.py::test_outside"),
                "OBL-B": obligation(NODE),
            },
        )
        status, directories, stderr = self.all_mode()
        self.assertEqual((status, len(directories)), (2, 1))
        self.assertIn("OBL-A incomplete - pytest harness input is outside", stderr)
        self.assertTrue((Path(directories[0]) / "OBL-B.json").is_file())

    def test_decision_without_pytest_evaluations_is_incomplete(self):
        self.write_policy(1, {"EVAL-001": DIGEST})
        status, directories, stderr = self.all_mode()
        self.assertEqual((status, directories), (2, []))
        self.assertIn("requires no pytest evaluation", stderr)

    def test_mode_flags_are_mutually_exclusive(self):
        self.write_policy(1, {IDENT: DIGEST})
        policy = ("--policy", str(self.policy), "--decision", "merge")
        selection = ("--criterion", "importer.SC1", "--test", NODE)
        for flags, message in (
            (("--all", *policy, *selection), "not --criterion"),
            (("--all", *policy, "--runs", "2"), "not --criterion, --test or --runs"),
            (("--all", "--decision", "merge"), "--all requires --policy and --decision"),
            (("--all", "--policy", str(self.policy)), "--all requires --policy and --decision"),
            ((), "select one test with --criterion and --test, or use --all"),
            (("--criterion", "importer.SC1"), "select one test"),
            ((*selection, *policy), "only with --all"),
        ):
            with self.subTest(flags=flags):
                status, directories, stderr = self.produce_all(*flags)
                self.assertEqual((status, directories), (2, []))
                self.assertIn(message, stderr)

    def test_criterion_with_several_tests_is_resolved_by_its_fingerprint(self):
        self.test.write_text(
            "import pytest\n"
            + MARKED
            + "    pass\n\n"
            + MARKED.replace("importer(", "second(")
            + "    pass\n"
        )
        self.approve_harness()
        report = scan(Config(root=self.root))
        second = "tests/test_importer.py::test_second"
        selected = select_test(report, TestSelection("importer.SC1", second))
        fingerprint = criterion_fingerprint(
            self.root, selected.criteria["importer.SC1"], selected.links
        )
        self.write_policy(1, {IDENT: fingerprint})
        (planned,) = plan_pytest_evaluations(self.policy, "merge", report, self.root)
        self.assertEqual(planned.selection, TestSelection("importer.SC1", second))
        self.write_policy(1, {IDENT: DIGEST})
        (planned,) = plan_pytest_evaluations(self.policy, "merge", report, self.root)
        self.assertIsNone(planned.selection)
        self.assertIn("links 2 pytest tests and 0 match the policy fingerprint", planned.problem)

    def test_inactive_criterion_cannot_be_selected(self):
        docs = self.root / "docs" / "goals" / "importer.md"
        docs.write_text(
            docs.read_text().replace("**[importer.SC1]**", "**[importer.SC1]** (pending)")
        )
        self.write_policy(1, {IDENT: DIGEST})
        report = scan(Config(root=self.root))
        (planned,) = plan_pytest_evaluations(self.policy, "merge", report, self.root)
        self.assertEqual(planned.problem, "criterion importer.SC1 is not active")

    def test_runs_from_the_policy_apply_to_criteria_evaluations(self):
        self.write_policy(1, {IDENT: DIGEST}, runs={IDENT: 2})
        status, directories, stderr = self.all_mode()
        self.assertEqual(status, 0, stderr)
        receipt = json.loads((Path(directories[0]) / f"{IDENT}.json").read_text())
        self.assertEqual(receipt["run_count"], 2)
        self.write_policy(1, {IDENT: DIGEST}, runs={IDENT: 0})
        status, _, stderr = self.all_mode()
        self.assertEqual(status, 2)
        self.assertIn("integer from 1 through 20", stderr)
