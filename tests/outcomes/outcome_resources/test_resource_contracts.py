"""Resource-intensive contracts require bounded, independently proved resource obligations (bead dat-717)."""

from pathlib import Path

from delivery_assurance.outcomes.outcome_graph.outcome_graph_domain import (
    compile_outcomes,
)
from delivery_assurance.outcomes.phase_evidence.phase_evidence_domain import (
    evaluate_clause,
)
from delivery_assurance.platform.documents import GateError
from tests.outcomes.outcome_case import OutcomeTests


class ResourceTests(OutcomeTests):
    def resource_profile(self):
        import copy

        profile = {
            "version": 1,
            "id": "resource-safety-v1",
            "phases": ["merge", "pre-release"],
            "obligations": {},
            "capabilities": {"native-test-v1": ["native-test-result-v1"]},
        }
        self.catalog["profile"] = profile["id"]
        self.contract["significance"].append("resource-intensive")
        roles = ("read", "execution", "admission", "other-read", "cancel", "release")
        self.contract["boundaries"] = {role: role for role in roles}
        base_clause = self.contract["clauses"][0]
        for clause_id, observed in (
            ("scaling", ("execution",)),
            ("capacity", ("admission", "execution")),
            ("responsive", ("admission", "execution", "other-read")),
            ("cancel-safe", ("execution", "cancel", "release")),
            ("input-limit", ("admission", "execution")),
        ):
            clause = copy.deepcopy(base_clause)
            clause.update(id=clause_id, kind="invariant", expect=clause_id)
            for phase in profile["phases"]:
                name = f"{clause_id}-{phase}"
                positive = {
                    **self.proofs[phase],
                    "selector": f"tests/test_orders.py::test_{clause_id.replace('-', '_')}[correct]",
                    "definition_files": ["tests/test_orders.py", "contract.json"],
                    "observes": list(observed),
                    "requires": ["native-test-result-v1"],
                }
                self.proofs[name] = positive
                self.proofs[name + "-bad"] = {
                    **positive,
                    "mode": "negative-control",
                    "scenario": "wrong",
                    "selector": positive["selector"].replace("[correct]", "[wrong]"),
                    "control": {"against": name, "perturbation": "unsafe resource policy"},
                }
                clause["proofs"][phase] = [{"proof": name, "assertion": "value"}]
            clause["negative"] = [
                {
                    "proof": f"{clause_id}-{phase}-bad",
                    "assertion": "value",
                    "against": f"{clause_id}-{phase}",
                }
                for phase in profile["phases"]
            ]
            self.contract["clauses"].append(clause)
        self.contract["resources"] = {
            "input_processing": "streaming",
            "workload": {
                "unit": "bytes",
                "sizes": [65536, 8388608],
                "description": "input payload size",
            },
            "limits": {
                "memory": {
                    "metric": "memory",
                    "unit": "bytes",
                    "scope": "peak traced Python allocation of one execution",
                    "maximum": 524288,
                    "max_growth": 262144,
                }
            },
            "max_concurrent_per_worker": 1,
            "execution_boundary": "execution",
            "scaling_clause": "scaling",
            "admission": {"boundary": "admission", "clause": "capacity"},
            "responsiveness": {
                "operation": "health.read",
                "boundary": "other-read",
                "max_elapsed_ms": 250,
                "clause": "responsive",
            },
            "cancellation": {
                "preserve_resources_until_execution_stops": True,
                "boundary": "cancel",
                "release_boundary": "release",
                "clause": "cancel-safe",
            },
        }
        source = Path(__file__).parent / "fixtures" / "resource_cases.py"
        self.write("tests/test_orders.py", source.read_text())
        return profile

    def test_resource_contract_admission_and_protected_applicability(self):
        import copy

        from delivery_assurance.outcomes.contract.contract_domain import admit, contract_lock

        profile = self.resource_profile()
        admission = self.admit(approved_profile=profile)
        inventory = {
            "version": 1,
            "operations": {"orders.create": "orders"},
            "resource_intensive_operations": ["orders.create"],
            "cancellable_resource_operations": ["orders.create"],
        }
        findings = {"version": 1, "open": []}
        admit(admission, inventory, contract_lock(admission), findings)
        for field in ("resource_intensive_operations", "cancellable_resource_operations"):
            with (
                self.subTest(field=field),
                self.assertRaisesRegex(GateError, "protected.*inventory"),
            ):
                admit(admission, {**inventory, field: []}, contract_lock(admission), findings)
        contract = copy.deepcopy(self.contract)
        self.contract["significance"].remove("resource-intensive")
        self.contract.pop("resources")
        removed = self.admit(approved_profile=profile)
        with self.assertRaisesRegex(GateError, "protected resource_intensive_operations inventory"):
            admit(removed, inventory, contract_lock(removed), findings)
        for mutate, expected in [
            (lambda c: c.pop("resources"), "resource-intensive classification"),
            (lambda c: c["resources"]["workload"].update(sizes=[65536]), "at least two"),
            (
                lambda c: c["resources"]["workload"].update(sizes=[8388608, 65536]),
                "strictly increasing",
            ),
            (lambda c: c["resources"]["limits"]["memory"].update(maximum=True), "expected integer"),
            (lambda c: c["resources"]["limits"]["memory"].update(unit="seconds"), "incompatible"),
            (
                lambda c: c["resources"]["limits"]["memory"].update(max_growth=999999),
                "growth exceeds",
            ),
            (lambda c: c["resources"].update(max_concurrent_per_worker=0), "per-worker"),
            (lambda c: c["resources"].update(input_processing="bounded"), "maximum input"),
            (
                lambda c: c["resources"]["admission"].update(clause="scaling"),
                "independent assertion",
            ),
            (
                lambda c: c["resources"]["responsiveness"].update(operation="orders.create"),
                "unrelated operation",
            ),
            (
                lambda c: c["resources"]["cancellation"].update(
                    preserve_resources_until_execution_stops=False
                ),
                "preserve resources",
            ),
        ]:
            self.contract = copy.deepcopy(contract)
            mutate(self.contract)
            with self.subTest(expected=expected), self.assertRaisesRegex(GateError, expected):
                self.admit(approved_profile=profile)
        self.contract = copy.deepcopy(contract)
        self.contract["resources"]["input_processing"] = "bounded"
        self.contract["resources"]["workload"].update(
            max_input_units=8388608, input_limit_clause="input-limit"
        )
        bounded = self.admit(approved_profile=profile)
        self.assertNotEqual(contract_lock(bounded), contract_lock(admission))
        self.assertNotEqual(
            bounded.definition_digests["scaling-merge"],
            admission.definition_digests["scaling-merge"],
        )
        with self.assertRaisesRegex(GateError, "approved lock"):
            admit(bounded, inventory, contract_lock(admission), findings)
        self.contract = copy.deepcopy(contract)
        self.contract["resources"]["cancellation"] = {
            "not_applicable": "synchronous uninterruptible computation"
        }
        no_cancel = self.admit(approved_profile=profile)
        with self.assertRaisesRegex(GateError, "protected cancellable_resource_operations"):
            admit(no_cancel, inventory, contract_lock(no_cancel), findings)
        admit(
            no_cancel,
            {**inventory, "cancellable_resource_operations": []},
            contract_lock(no_cancel),
            findings,
        )
        self.contract = contract
        for name, mutate, expected in [
            ("capacity-merge", lambda p: p.update(requires=[]), "nonempty identifier"),
            ("capacity-merge", lambda p: p.pop("requires"), "mismatched control capabilities"),
            (
                "capacity-merge",
                lambda p: p["definition_files"].remove("contract.json"),
                "budget not bound",
            ),
            (
                "scaling-merge-bad",
                lambda p: p.update(selector="tests/test_orders.py::test_capacity[wrong]"),
                "same native oracle",
            ),
        ]:
            original = copy.deepcopy(self.proofs[name])
            mutate(self.proofs[name])
            with self.subTest(expected=expected), self.assertRaisesRegex(GateError, expected):
                self.admit(approved_profile=profile)
            self.proofs[name] = original

    def test_resource_contract_real_native_positive_and_counterexamples(self):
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
        )
        from delivery_assurance.outcomes.phase_evidence.phase_evidence_service import (
            ProtectedFileEvidence,
        )

        profile = self.resource_profile()
        self.contract["resources"]["input_processing"] = "bounded"
        self.contract["resources"]["workload"].update(
            max_input_units=8388608, input_limit_clause="input-limit"
        )
        admission = self.admit(approved_profile=profile)
        scope = PhaseScope("candidate", "environment", "merge")
        fingerprint = "sha256:" + "b" * 64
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
        store = self.root / "evidence"
        store.mkdir()
        for clause in ("scaling", "capacity", "responsive", "cancel-safe", "input-limit"):
            names = (clause + "-merge", clause + "-merge-bad")
            for name in names:
                run = run_pytest_case(
                    sys.executable, self.root, admission.proofs[name]["selector"], inputs
                )
                issue_native_receipt(admission, name, scope, approved, run, self.root, store, name)
            resolver = ProtectedFileEvidence(
                admission,
                store,
                {(scope, name): approved for name in names},
                60,
                lambda: datetime.now(timezone.utc),
                capability_validators={CAPABILITY: verify_native_capability},
            )
            leaf = next(
                leaf for leaf in compile_outcomes(admission, "merge") if leaf.clause == clause
            )
            observations = resolver.observe(leaf, scope)
            self.assertEqual({row.outcome for row in observations}, {"pass", "fail"}, clause)
            result = evaluate_clause(
                admission,
                "orders.create",
                clause,
                "merge",
                "candidate",
                "environment",
                observations,
            )
            self.assertEqual(result.verdict, "unproven", clause)
            bad = next(row for row in observations if row.outcome == "fail")
            # A genuine missing observation is incomplete, never a passed limit.
            complete = tuple(row for row in observations if row is not bad)
            self.assertEqual(
                evaluate_clause(
                    admission,
                    "orders.create",
                    clause,
                    "merge",
                    "candidate",
                    "environment",
                    complete,
                ).status,
                "incomplete",
                clause,
            )
