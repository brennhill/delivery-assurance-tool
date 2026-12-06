"""Contract admission, protected inventory, lock, profiles, jobs and affected selection (bead dat-717)."""

import dataclasses

from delivery_assurance.outcomes.contract.contract_domain import plan_jobs
from delivery_assurance.outcomes.outcome_graph.outcome_graph_domain import (
    compile_outcomes,
)
from delivery_assurance.platform.documents import GateError
from tests.outcomes.outcome_case import OutcomeTests


class ContractTests(OutcomeTests):
    def test_plan_requires_positive_and_same_assertion_control(self):
        admission = self.admit()
        self.assertEqual(
            set(plan_jobs(admission, "merge", "candidate", "environment")["jobs"]),
            {"merge", "merge-bad"},
        )
        self.assertEqual(
            self.evaluate(admission, self.observations(admission)).status, "incomplete"
        )

    def test_missing_control_and_coverage_rejected(self):
        self.contract["clauses"][0]["negative"].pop()
        with self.assertRaisesRegex(GateError, "unqualified"):
            self.admit()
        self.contract["clauses"][0]["negative"].append(
            {"proof": "pre-release-bad", "assertion": "value", "against": "pre-release"}
        )
        self.contract["effects"]["untested"] = "also effects"
        self.contract["scenarios"]["correct"]["effects"].append("untested")
        with self.assertRaisesRegex(GateError, "uncovered"):
            self.admit()

    def test_planning_reports_unimplemented_selector_but_jobs_refuse(self):
        self.write("tests/test_orders.py", "def renamed(): pass\n")
        self.assertTrue(self.admit(planning=True).missing_selectors)
        with self.assertRaisesRegex(GateError, "unresolved native"):
            self.admit()

    def test_definition_change_invalidates_receipt(self):
        first = self.admit()
        observations = self.observations(first)
        self.write(
            "tests/test_orders.py",
            '@pytest.mark.criterion("orders.SC1")\ndef test_order():\n    assert 1 == 2\n',
        )
        second = self.admit()
        self.assertNotEqual(first.definition_digests, second.definition_digests)
        self.assertEqual(self.evaluate(second, observations).status, "incomplete")

    def test_protected_admission_rejects_missing_inventory_or_unapproved_changes(self):
        from delivery_assurance.outcomes.contract.contract_domain import admit, contract_lock

        admission = self.admit()
        inventory = {"version": 1, "operations": {"orders.create": "orders"}}
        lock = contract_lock(admission)
        findings = {"version": 1, "open": []}
        self.assertIs(admit(admission, inventory, lock, findings), admission)
        for changed in [
            {"version": 1, "operations": {"orders.create": "wrong"}},
            {"version": 1, "operations": {"orders.create": "orders", "orders.cancel": "orders"}},
        ]:
            with self.assertRaises(GateError):
                admit(admission, changed, lock, findings)
        with self.assertRaisesRegex(GateError, "findings"):
            admit(admission, inventory, lock, {"version": 1, "open": ["SEM-01"]})
        self.contract["clauses"][0]["expect"] = "different intended meaning"
        with self.assertRaisesRegex(GateError, "approved lock"):
            admit(self.admit(), inventory, lock, findings)

    def test_protected_profile_obligation_capability_and_lock(self):
        from delivery_assurance.outcomes.contract.contract_domain import admit, contract_lock

        self.catalog["profile"] = "product-v1"
        profile = {
            "version": 1,
            "id": "product-v1",
            "phases": ["merge", "pre-release"],
            "obligations": {
                "read-result": {
                    "kind": "outcome",
                    "boundary": "read",
                    "capability": "native-test-result-v1",
                },
                "no-partial": {"kind": "partial"},
            },
            "capabilities": {"native-test-v1": ["native-test-result-v1"]},
        }
        for proof in self.proofs.values():
            proof["requires"] = ["native-test-result-v1"]
        with self.assertRaisesRegex(GateError, "profile"):
            self.admit()
        with self.assertRaisesRegex(GateError, "no-partial"):
            self.admit(approved_profile=profile)
        self.contract["dispositions"] = [
            {
                "obligation": "no-partial",
                "status": "not_applicable",
                "reason": "pure atomic operation",
                "approval": "owner-review-1",
            }
        ]
        admission = self.admit(approved_profile=profile)
        lock = contract_lock(admission)
        inventory = {"version": 1, "operations": {"orders.create": "orders"}}
        self.assertIs(admit(admission, inventory, lock, {"version": 1, "open": []}), admission)
        good, bad = self.observations(admission)
        self.assertEqual(self.evaluate(admission, (good, bad)).status, "incomplete")
        self.assertEqual(
            self.evaluate(
                admission,
                tuple(
                    dataclasses.replace(row, capabilities=("native-test-result-v1",))
                    for row in (good, bad)
                ),
            ).status,
            "incomplete",
        )
        profile["obligations"]["no-partial"]["boundary"] = "persistence"
        changed = self.admit(approved_profile=profile)
        with self.assertRaisesRegex(GateError, "approved lock"):
            admit(changed, inventory, lock, {"version": 1, "open": []})

    def test_affected_selection_requires_full_admission_and_shared_dependencies(self):
        from delivery_assurance.outcomes.contract.contract_domain import contract_lock
        from delivery_assurance.outcomes.contract.contract_service import select_affected

        for proof in self.proofs.values():
            proof["dependencies"] = ["orders", "warehouse"]
        admission = self.admit()
        lock = contract_lock(admission)
        inventory = {"version": 1, "operations": {"orders.create": "orders"}}
        findings = {"version": 1, "open": []}
        systems = {
            "orders": {"paths": ["src/orders.py"], "depends_on": []},
            "warehouse": {"paths": ["src/warehouse.py"], "depends_on": []},
            "media": {"paths": ["src/media.py"], "depends_on": []},
        }
        selected, _ = select_affected(
            admission, inventory, lock, findings, systems, [], ["src/warehouse.py"]
        )
        self.assertEqual(set(selected.operations), {"orders.create"})
        from delivery_assurance.outcomes.phase_evidence.phase_evidence_domain import complete

        with self.assertRaisesRegex(GateError, "full approved inventory"):
            complete(selected, "candidate", {}, ())
        selected, _ = select_affected(
            admission, inventory, lock, findings, systems, [], ["src/media.py"]
        )
        self.assertEqual(selected.operations, {})
        with self.assertRaisesRegex(GateError, "no enrolled"):
            compile_outcomes(selected, "merge")
        with self.assertRaisesRegex(GateError, "inventory"):
            select_affected(
                admission,
                {"version": 1, "operations": {"other": "media"}},
                lock,
                findings,
                systems,
                [],
                ["src/media.py"],
            )

    def test_affected_paths_must_be_normalized_and_declarations_trigger_all(self):
        from delivery_assurance.outcomes.contract.contract_domain import contract_lock
        from delivery_assurance.outcomes.contract.contract_service import select_affected

        self.catalog["operations"]["orders.create"]["anchors"] = ["./src/orders.py"]
        with self.assertRaisesRegex(GateError, "normalized"):
            self.admit()
        self.catalog["operations"]["orders.create"]["anchors"] = ["src/orders.py"]
        for proof in self.proofs.values():
            proof["definition_files"] = ["./tests/test_orders.py"]
        with self.assertRaisesRegex(GateError, "normalized"):
            self.admit()
        for proof in self.proofs.values():
            proof["definition_files"] = ["tests/test_orders.py"]
        admission = self.admit()
        systems = {
            "orders": {"paths": ["src/orders.py"], "depends_on": []},
            "config": {"paths": ["contract.json"], "depends_on": []},
        }
        selected, reason = select_affected(
            admission,
            {"version": 1, "operations": {"orders.create": "orders"}},
            contract_lock(admission),
            {"version": 1, "open": []},
            systems,
            [],
            ["contract.json"],
        )
        self.assertEqual(set(selected.operations), {"orders.create"})
        self.assertEqual(reason, "outcome declaration changed")
