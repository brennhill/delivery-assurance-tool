"""YAML and JSON declarations author the same contract; ambiguous YAML is refused (bead dat-717)."""

import json

from delivery_assurance.outcomes.outcome_declaration.outcome_declaration_service import (
    read_document,
)
from delivery_assurance.outcomes.outcome_graph.outcome_graph_domain import (
    compile_outcomes,
)
from delivery_assurance.platform.documents import GateError
from tests.outcomes.outcome_case import OutcomeTests


class DeclarationTests(OutcomeTests):
    def test_yaml_json_authoring_equivalence_and_invalid_yaml(self):
        import yaml

        first = self.admit()
        self.catalog["operations"]["orders.create"]["contract"] = "contract.yaml"
        self.catalog["proof_registries"] = ["proofs.yaml"]
        self.write("contract.yaml", yaml.safe_dump(self.contract))
        self.write(
            "proofs.yaml",
            yaml.safe_dump(json.loads(json.dumps({"version": 1, "proofs": self.proofs}))),
        )
        second = self.admit()
        self.assertEqual(compile_outcomes(first, "merge"), compile_outcomes(second, "merge"))
        for source in [
            "a: 1\na: 2",
            "a: &anchor 1\nb: *anchor",
            "a: yes",
            "a: 2026-01-01",
            "a: .nan",
            "a: !!str yes",
            "a: 1\n---\nb: 2",
        ]:
            self.write("bad.yaml", source)
            with self.assertRaises(GateError):
                read_document(self.root / "bad.yaml")
