"""Validate the policy's optional per-evaluation run counts (dat-prd.7)."""

import json
import tempfile
import unittest
from pathlib import Path

from delivery_assurance.gating.policy.policy_domain import (
    MAX_RUNS,
    load_runs,
    required_evaluations,
)
from delivery_assurance.platform.documents import GateError

DIGEST = "sha256:" + "a" * 64
OBLIGATION = {
    "property": "importer@1",
    "assumptions": [],
    "subject": "importer-impl@1",
    "verifier": "pytest@9",
    "configuration": DIGEST,
    "evaluation": DIGEST,
    "verification": {"kind": "test", "test": "tests/test_a.py::test_a"},
}


class RunsPolicyTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.policy = Path(temporary.name) / "policy.json"

    def write(self, version=1, **extra):
        entry = DIGEST if version == 1 else OBLIGATION
        self.policy.write_text(
            json.dumps({"version": version, "decisions": {"merge": {"E1": entry}}, **extra})
        )

    def test_absent_runs_means_one_run_each(self):
        self.write()
        self.assertEqual(load_runs(self.policy), {})

    def test_accepted_counts(self):
        for count in (1, 2, MAX_RUNS):
            with self.subTest(count=count):
                self.write(runs={"E1": count})
                self.assertEqual(load_runs(self.policy), {"E1": count})

    def test_rejected_counts_and_shapes(self):
        for count in (0, -1, MAX_RUNS + 1, True, "3", 2.0, None):
            with self.subTest(count=count):
                self.write(runs={"E1": count})
                with self.assertRaisesRegex(GateError, "integer from 1 through 20"):
                    load_runs(self.policy)
        for runs in ([], "E1", 3):
            with self.subTest(runs=runs):
                self.write(runs=runs)
                with self.assertRaisesRegex(GateError, "map evaluation IDs to run counts"):
                    load_runs(self.policy)

    def test_runs_must_name_a_required_evaluation(self):
        self.write(runs={"E2": 2})
        with self.assertRaisesRegex(GateError, "'E2', which no decision requires"):
            load_runs(self.policy)

    def test_runs_never_change_fingerprints(self):
        for version in (1, 2):
            with self.subTest(version=version):
                self.write(version)
                before = required_evaluations(self.policy, "merge")
                self.write(version, runs={"E1": 5})
                self.assertEqual(required_evaluations(self.policy, "merge"), before)


if __name__ == "__main__":
    unittest.main()
