"""Clause evaluation, phase completion, the leaf validator bridge and the protected receipt store (bead dat-717)."""

import dataclasses
import json
from pathlib import Path

from delivery_assurance.platform.documents import GateError
from tests.outcomes.outcome_case import OutcomeTests


class ClauseEvidenceTests(OutcomeTests):
    def test_wrong_result_cannot_pass_despite_completed_execution(self):
        admission = self.admit()
        good, bad = self.observations(admission)
        report = self.evaluate(admission, [dataclasses.replace(good, outcome="fail"), bad])
        self.assertEqual(report.verdict, "unproven")
        self.assertFalse(report.contradictions)
        report = self.evaluate(admission, [good, dataclasses.replace(bad, outcome="pass")])
        self.assertEqual(report.verdict, "unproven")
        self.assertFalse(report.contradictions)

    def test_control_failure_without_same_assertion_is_incomplete(self):
        admission = self.admit()
        good, bad = self.observations(admission)
        for variation in [
            dataclasses.replace(bad, assertion_definition="other"),
            dataclasses.replace(bad, execution="timeout"),
            dataclasses.replace(bad, candidate="old"),
            dataclasses.replace(bad, environment="wrong"),
        ]:
            self.assertEqual(self.evaluate(admission, [good, variation]).status, "incomplete")
        self.assertEqual(self.evaluate(admission, [good, bad, bad]).status, "incomplete")
        self.assertEqual(self.evaluate(admission, [good]).status, "incomplete")

    def test_failure_and_missing_evidence_are_both_retained(self):
        admission = self.admit()
        good, _ = self.observations(admission)
        report = self.evaluate(admission, [dataclasses.replace(good, outcome="fail")])
        self.assertEqual(report.verdict, "unproven")
        self.assertTrue(report.incomplete)
        self.assertFalse(report.contradictions)

    def test_phase_completion_and_leaf_bridge_use_same_scope(self):
        from delivery_assurance.outcomes.phase_evidence.phase_evidence_domain import (
            PhaseScope,
            complete,
            verify_phase,
        )
        from delivery_assurance.outcomes.phase_evidence.phase_evidence_service import leaf_validator

        admission = self.admit()
        initial = self.observations(admission)

        class Adapter:
            def observe(self, leaf, scope):  # noqa: ARG002 — the adapter protocol signature.
                if scope.decision == "merge":
                    return initial
                return tuple(
                    dataclasses.replace(
                        row,
                        proof=row.proof.replace("merge", "pre-release"),
                        definition=admission.definition_digests[
                            row.proof.replace("merge", "pre-release")
                        ],
                        phase="pre-release",
                        environment="integrated",
                    )
                    for row in initial
                )

        adapter = Adapter()
        merge = PhaseScope("candidate", "environment", "merge")
        release = PhaseScope("candidate", "integrated", "pre-release")
        first, second = (verify_phase(admission, scope, adapter) for scope in (merge, release))
        environments = {"merge": "environment", "pre-release": "integrated"}
        self.assertEqual(
            complete(admission, "candidate", environments, [first, second]), "incomplete"
        )
        self.assertEqual(
            complete(admission, "other-candidate", environments, [first, second]), "incomplete"
        )
        with self.assertRaises(GateError):
            complete(admission, "candidate", environments, [first, first])
        with self.assertRaises(GateError):
            complete(
                admission,
                "candidate",
                environments,
                [first, dataclasses.replace(second, reports=())],
            )
        result_path = self.root / "results.jsonl"
        score, errors = leaf_validator(
            admission, first.compiled[0], merge, adapter, self.root / "artifacts", result_path
        )
        self.assertEqual((score, errors), (0.0, []))
        actual = json.loads(result_path.read_text())
        self.assertEqual(actual["fingerprint"], first.compiled[0].fingerprint)
        self.assertEqual(actual["outcome"], "incomplete")
        self.assertTrue(Path(actual["evidence"]).is_file())

    def test_protected_receipt_store_validates_scope_issuer_and_artifacts(self):
        import hashlib
        from datetime import datetime, timezone

        from delivery_assurance.outcomes.phase_evidence.phase_evidence_domain import (
            ApprovedInput,
            PhaseScope,
            verify_phase,
        )
        from delivery_assurance.outcomes.phase_evidence.phase_evidence_service import (
            ProtectedFileEvidence,
        )

        admission = self.admit()
        scope = PhaseScope("candidate", "environment", "merge")
        fingerprint = "sha256:" + "a" * 64
        approved = ApprovedInput("controller", fingerprint, fingerprint, {"orders": "git:commit"})
        store = self.root / "protected-store"
        store.mkdir()
        artifact = store / "native-report.txt"
        artifact.write_text("Native report from trusted runner")
        evidence_hash = "sha256:" + hashlib.sha256(artifact.read_bytes()).hexdigest()
        inputs = {}
        receipts = {}
        for name, outcome in [("merge", "pass"), ("merge-bad", "fail")]:
            inputs[(scope, name)] = approved
            proof = admission.proofs[name]
            receipt = {
                "version": 1,
                "receipt_id": name,
                "issuer": approved.issuer,
                "proof": name,
                "adapter": proof["adapter"],
                "adapter_digest": fingerprint,
                "definition": admission.definition_digests[name],
                "candidate": scope.candidate,
                "candidate_components": approved.candidate_components,
                "environment": scope.environment,
                "input_digest": fingerprint,
                "selector": proof["selector"],
                "scenario": proof["scenario"],
                "mode": proof["mode"],
                "run_id": "run",
                "phase": scope.decision,
                "started_at": "2026-12-04T12:00:00+00:00",
                "finished_at": "2026-12-04T12:00:01+00:00",
                "execution": "completed",
                "observations": [
                    {
                        "id": "value",
                        "outcome": outcome,
                        "assertion_definition": fingerprint,
                        "boundaries": ["read"],
                        "evidence": ["native"],
                    }
                ],
                "artifacts": {"native": {"ref": artifact.name, "sha256": evidence_hash}},
            }
            path = store / ProtectedFileEvidence.receipt_name(name, scope)
            path.write_text(json.dumps(receipt))
            receipts[name] = (path, receipt)
        adapter = ProtectedFileEvidence(
            admission,
            store,
            inputs,
            60,
            lambda: datetime(2026, 12, 4, 12, 0, 30, tzinfo=timezone.utc),
        )
        self.assertEqual(verify_phase(admission, scope, adapter).status, "incomplete")
        path, receipt = receipts["merge"]
        for change in [
            {"issuer": "candidate"},
            {"input_digest": "sha256:" + "b" * 64},
            {"phase": "pre-release"},
            {"finished_at": "2026-12-04T11:00:00+00:00"},
        ]:
            path.write_text(json.dumps({**receipt, **change}))
            self.assertEqual(verify_phase(admission, scope, adapter).status, "incomplete")
        path.write_text(json.dumps(receipt))
        artifact.write_text("tampered report")
        self.assertEqual(verify_phase(admission, scope, adapter).status, "incomplete")
