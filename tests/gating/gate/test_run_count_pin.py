"""The gate treats a result with fewer runs than the policy requires as incomplete (dat-prd.7)."""

import json

from delivery_assurance.gating.gate.gate_service import (
    GateRequest,
    check_evaluation,
    evidence_scope,
)
from delivery_assurance.gating.policy.policy_domain import EvaluationRequirement
from tests.gating.gate.test_gate import (
    CANDIDATE,
    ENVIRONMENT,
    FINGERPRINT,
    GateCase,
    receipt,
    score,
)

IDENT = "EVAL-001"


class RunCountPinTests(GateCase):
    def write_runs_policy(self, runs):
        data = {"version": 1, "decisions": {"merge": {IDENT: FINGERPRINT}}, "runs": runs}
        self.policy.write_text(json.dumps(data))

    def gate_with(self, **overrides):
        return self.gate([score(IDENT, 1)], [receipt(IDENT, "pass", **overrides)])

    def test_result_needs_at_least_the_required_runs(self):
        self.write_runs_policy({IDENT: 3})
        for count in (3, 4, 20):
            with self.subTest(count=count):
                self.assert_status(self.gate_with(run_count=count), 0)
        for overrides in ({"run_count": 2}, {"run_count": 1}, {}, {"run_count": "3"}):
            with self.subTest(overrides=overrides):
                result = self.gate_with(**overrides)
                self.assert_status(result, 2)
                self.assertIn(f"{IDENT} incomplete - stale or mismatched", result.stderr)
                self.assertIn("(run_count)", result.stderr)

    def test_one_run_or_no_entry_pins_nothing(self):
        for runs in ({IDENT: 1}, {}):
            with self.subTest(runs=runs):
                self.write_runs_policy(runs)
                self.assert_status(self.gate_with(), 0)

    def test_invalid_runs_block_before_scoring(self):
        self.write_runs_policy({"EVAL-404": 2})
        result = self.gate_with(run_count=2)
        self.assert_status(result, 2)
        self.assertIn("@gate incomplete - runs names 'EVAL-404'", result.stderr)
        self.assertFalse(any(self.logs.glob("run-*/scores.json")))

    def test_scope_pins_run_count_only_above_one(self):
        request = GateRequest(self.root, self.policy, "merge", CANDIDATE, ENVIRONMENT, self.logs)
        requirement = EvaluationRequirement(FINGERPRINT)
        self.assertNotIn("run_count", evidence_scope(request, requirement))
        self.assertNotIn("run_count", evidence_scope(request, requirement, 1))
        scope = evidence_scope(request, requirement, 2)
        self.assertEqual(scope["run_count"], 2)
        scores = [score(IDENT, 1)]
        for count, status in ((2, 0), (1, 2), (True, 2), (None, 2)):
            with self.subTest(count=count):
                result = receipt(IDENT, "pass", run_count=count)
                self.assertEqual(check_evaluation(scores, [result], scope)[0], status)
