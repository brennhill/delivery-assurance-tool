"""Shared outcome contract fixture: one order operation with merge and pre-release proofs (bead dat-717)."""

import dataclasses
import json
import tempfile
import unittest
from pathlib import Path

from delivery_assurance.outcomes.contract.contract_service import load_catalog
from delivery_assurance.outcomes.phase_evidence.phase_evidence_domain import (
    ObservedAssertion,
    evaluate_clause,
)
from delivery_assurance.traceability.criterion.criterion_service import Config, scan


class OutcomeTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        self.write(
            "docs/goals/orders.md",
            "# Orders\n\n## Success criteria\n\n- **[orders.SC1]** The correct order exists.\n",
        )
        self.write(
            "tests/test_orders.py",
            '@pytest.mark.criterion("orders.SC1")\ndef test_order():\n    assert True\n',
        )
        self.proofs = {}
        positive, negative = {}, []
        for phase in ("merge", "pre-release"):
            base = {
                "adapter": "native-test-v1",
                "selector": "tests/test_orders.py::test_order",
                "scenario": "correct",
                "mode": "positive",
                "decision": phase,
                "criteria": ["orders.SC1"],
                "assertions": ["value"],
                "observes": ["read"],
                "dependencies": ["orders"],
                "definition_files": ["tests/test_orders.py"],
                "fixtures": ["fixture"],
                "resource_profile": "default",
            }
            self.proofs[phase] = base
            self.proofs[phase + "-bad"] = {
                **base,
                "mode": "negative-control",
                "scenario": "wrong",
                "selector": base["selector"] + "[wrong]",
                "control": {"against": phase, "perturbation": "successful wrong order"},
            }
            positive[phase] = [{"proof": phase, "assertion": "value"}]
            negative.append({"proof": phase + "-bad", "assertion": "value", "against": phase})

        def excluded():
            return {"none": {"reason": "not part of this operation", "approval": "APPROVAL-1"}}

        self.contract = {
            "version": 2,
            "operation": "orders.create",
            "owner": "orders",
            "entrypoint": "Create order",
            "significance": ["durable"],
            "boundaries": {"read": "read stored order"},
            "effects": {"order": "new order"},
            "scenarios": {"correct": {"context": "valid order", "effects": ["order"]}},
            "clauses": [
                {
                    "id": "deliver",
                    "kind": "outcome",
                    "scenario": "correct",
                    "effects": ["order"],
                    "expect": "correct order",
                    "criteria": ["orders.SC1"],
                    "proofs": positive,
                    "negative": negative,
                    "surface": "data",
                    "conditions": ["normal"],
                }
            ],
            "surfaces": {
                "visual": excluded(),
                "behavior": excluded(),
                "data": {"observed_at": "stored order read back after the call"},
                "side_effects": excluded(),
            },
            "conditions": {
                "normal": {},
                **{
                    name: excluded()
                    for name in (
                        "concurrent",
                        "retry",
                        "partial_failure",
                        "dependency_failure",
                        "unauthorized",
                        "limits",
                    )
                },
            },
            "relations": excluded(),
        }
        self.catalog = {
            "version": 1,
            "profile": "deterministic-pilot-v1",
            "operations": {
                "orders.create": {
                    "system": "orders",
                    "contract": "contract.json",
                    "anchors": ["src/orders.py"],
                }
            },
            "proof_registries": ["proofs.json"],
            "exclusions": [],
        }

    def write(self, name, text):
        path = self.root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)

    def admit(self, planning=False, approved_profile=None):  # noqa: FBT002 — ported test fixture.
        for name, value in [
            ("catalog", self.catalog),
            ("contract", self.contract),
            ("proofs", {"version": 1, "proofs": self.proofs}),
        ]:
            self.write(name + ".json", json.dumps(value))
        return load_catalog(
            self.root / "catalog.json",
            self.root,
            scan(Config(self.root)),
            planning=planning,
            approved_profile=approved_profile,
        )

    def observations(self, admission):
        good = ObservedAssertion(
            "merge",
            "value",
            admission.definition_digests["merge"],
            "candidate",
            "environment",
            "merge",
            "assertion-hash",
            "completed",
            "pass",
            ("read",),
            "trusted artifact",
        )
        bad = dataclasses.replace(
            good,
            proof="merge-bad",
            definition=admission.definition_digests["merge-bad"],
            outcome="fail",
        )
        return good, bad

    def evaluate(self, admission, observations):
        return evaluate_clause(
            admission, "orders.create", "deliver", "merge", "candidate", "environment", observations
        )
