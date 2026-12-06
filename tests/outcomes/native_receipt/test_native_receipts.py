"""Exact native pytest receipts detect wrong semantic output and refuse non-semantic failures (bead dat-717)."""

import json
import unittest

from delivery_assurance.platform.documents import GateError
from tests.outcomes.outcome_case import OutcomeTests


class NativeReceiptTests(OutcomeTests):
    @unittest.skipUnless(__import__("importlib").util.find_spec("pytest"), "requires native pytest")
    def test_actual_pytest_native_receipts_detect_wrong_semantic_output(self):
        import sys
        from datetime import datetime, timezone

        from delivery_assurance.outcomes.native_receipt.native_receipt_domain import (
            CAPABILITY,
            ExecutionInputs,
        )
        from delivery_assurance.outcomes.native_receipt.native_receipt_service import (
            issue_native_receipt,
            run_pytest_case,
            verify_native_capability,
        )
        from delivery_assurance.outcomes.phase_evidence.phase_evidence_domain import (
            ApprovedInput,
            PhaseScope,
            verify_phase,
        )
        from delivery_assurance.outcomes.phase_evidence.phase_evidence_service import (
            ProtectedFileEvidence,
        )

        self.catalog["profile"] = "native-test-profile-v1"
        profile = {
            "version": 1,
            "id": "native-test-profile-v1",
            "phases": ["merge", "pre-release"],
            "obligations": {
                "result": {"kind": "outcome", "boundary": "read", "capability": CAPABILITY}
            },
            "capabilities": {"native-test-v1": [CAPABILITY]},
        }
        for proof in self.proofs.values():
            proof["requires"] = [CAPABILITY]
            if proof["mode"] == "positive":
                proof["selector"] += "[correct]"
        scope = PhaseScope("candidate", "environment", "merge")
        fingerprint = "sha256:" + "a" * 64
        approved = ApprovedInput(
            "protected-fixture", fingerprint, fingerprint, {"orders": "git:fixture"}
        )
        inputs = ExecutionInputs(
            scope.candidate,
            scope.environment,
            fingerprint,
            fingerprint,
            approved.candidate_components,
        )
        for variant, oracle, expected in [
            ("strict", 'order["result"] == "expected"', "pass"),
            ("wrong-accepted", 'order["result"] in ("expected", "wrong")', "fail"),
        ]:
            self.write(
                "tests/test_orders.py",
                f"""import pytest

def create_order(force_wrong):
    # A successful operation can still deliver an incorrect business result.
    return dict(state="succeeded", order_id="order-1", result="wrong" if force_wrong else "expected")

@pytest.fixture
def order(request):
    actual = create_order(request.param)
    assert (actual["state"], actual["order_id"]) == ("succeeded", "order-1")
    return actual

@pytest.mark.criterion("orders.SC1")
@pytest.mark.parametrize("order", [False, True], ids=["correct", "wrong"], indirect=True)
def test_order(order):
    assert {oracle}
""",
            )
            admission = self.admit(approved_profile=profile)
            store = self.root / variant
            store.mkdir()
            for name in ("merge", "merge-bad"):
                proof = admission.proofs[name]
                run = run_pytest_case(sys.executable, self.root, proof["selector"], inputs)
                issue_native_receipt(
                    admission, name, scope, approved, run, self.root, store, variant + "-" + name
                )
            resolver = ProtectedFileEvidence(
                admission,
                store,
                {(scope, name): approved for name in ("merge", "merge-bad")},
                60,
                lambda: datetime.now(timezone.utc),
                capability_validators={CAPABILITY: verify_native_capability},
            )
            from delivery_assurance.outcomes.outcome_graph.outcome_graph_domain import (
                compile_outcomes,
            )

            (leaf,) = compile_outcomes(admission, scope.decision)
            actual = {row.proof: row.outcome for row in resolver.observe(leaf, scope)}
            self.assertEqual(
                actual, {"merge": "pass", "merge-bad": "fail" if expected == "pass" else "pass"}
            )
            self.assertEqual(verify_phase(admission, scope, resolver).verdict, "unproven")
            resolver = ProtectedFileEvidence(
                admission,
                store,
                {(scope, name): approved for name in ("merge", "merge-bad")},
                60,
                lambda: datetime.now(timezone.utc),
            )
            self.assertEqual(verify_phase(admission, scope, resolver).status, "incomplete")

    def test_exact_native_adapter_refuses_nonsemantic_failure(self):
        from delivery_assurance.outcomes.native_receipt.native_receipt_domain import exact_outcome

        selector = "tests/test_orders.py::test_order[wrong]"
        events = [
            {
                "selector": selector,
                "phase": phase,
                "outcome": "passed",
                "assertion_failure": False,
                "xfail": False,
            }
            for phase in ("setup", "call", "teardown")
        ]
        events[1].update(outcome="failed", assertion_failure=True)

        def report(exit_code=1):
            return json.dumps({"version": 1, "events": events, "exit_code": exit_code}).encode()

        self.assertEqual(exact_outcome(report(), selector, 1), "fail")
        events[1]["assertion_failure"] = False
        with self.assertRaisesRegex(GateError, "did not complete"):
            exact_outcome(report(), selector, 1)
        events[0].update(outcome="failed", assertion_failure=True)
        events[1]["assertion_failure"] = True
        with self.assertRaisesRegex(GateError, "setup/teardown"):
            exact_outcome(report(), selector, 1)
