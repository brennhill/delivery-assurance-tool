"""Version 2 contracts declare every surface, condition and relation, or approve its absence."""

import copy

from delivery_assurance.outcomes.outcome_surface.outcome_surface_domain import surface_matrix
from delivery_assurance.platform.documents import GateError
from tests.outcomes.outcome_case import OutcomeTests


class SurfaceTests(OutcomeTests):
    def clause(self, clause_id, **fields):
        clause = copy.deepcopy(self.contract["clauses"][0])
        clause["id"] = clause_id
        clause.pop("surface")
        clause.update(fields)
        self.contract["clauses"].append(clause)
        return clause

    def test_declared_surfaces_conditions_and_relations_are_admitted_and_locked(self):
        self.contract["surfaces"]["visual"] = {"observed_at": "confirmation page"}
        self.contract["conditions"]["retry"] = {}
        self.contract["conditions"]["leap_day"] = {"description": "orders placed on 29 February"}
        self.contract["relations"] = [{"id": "shown-total", "between": ["visual", "data"]}]
        self.clause("visible", surface="visual", conditions=["retry", "leap_day"])
        self.clause("agree", relation="shown-total", conditions=["normal"])
        contract = self.admit().operations["orders.create"]
        self.assertEqual(contract["relations"][0]["between"], ["visual", "data"])
        self.assertEqual(
            {c["id"]: c["conditions"] for c in contract["clauses"]}["visible"],
            ("leap_day", "retry"),
        )
        matrix = surface_matrix(contract)
        self.assertEqual(matrix["surfaces"]["visual"], {"clauses": ["visible"]})
        self.assertEqual(matrix["surfaces"]["data"], {"clauses": ["deliver"]})
        self.assertEqual(matrix["surfaces"]["side_effects"]["none"]["approval"], "APPROVAL-1")
        self.assertEqual(matrix["conditions"]["normal"], {"clauses": ["agree", "deliver"]})
        self.assertEqual(matrix["conditions"]["leap_day"], {"clauses": ["visible"]})
        self.assertIn("none", matrix["conditions"]["limits"])
        self.assertEqual(
            matrix["relations"],
            {"shown-total": {"between": ["visual", "data"], "clauses": ["agree"]}},
        )

    def test_version_one_is_refused_with_what_to_add(self):
        self.contract["version"] = 1
        with self.assertRaisesRegex(GateError, "version 1 is no longer accepted.*surfaces"):
            self.admit()

    def test_every_surface_condition_and_relations_must_be_declared(self):
        for key, missing, message in (
            ("surfaces", "side_effects", r"surfaces: missing \['side_effects'\]"),
            ("conditions", "unauthorized", r"missing standard condition\(s\) \['unauthorized'\]"),
        ):
            with self.subTest(missing=missing):
                saved = self.contract[key].pop(missing)
                with self.assertRaisesRegex(GateError, message):
                    self.admit()
                self.contract[key][missing] = saved
        del self.contract["relations"]
        with self.assertRaisesRegex(GateError, "unknown/missing fields: \\['relations'\\]"):
            self.admit()

    def test_none_needs_reason_and_approval(self):
        for target in ("surfaces", "conditions"):
            with self.subTest(target=target):
                key = "visual" if target == "surfaces" else "retry"
                self.contract[target][key] = {"none": {"reason": "not applicable"}}
                with self.assertRaisesRegex(
                    GateError, f"{key}: none needs a reason and an approval"
                ):
                    self.admit()
                self.contract[target][key]["none"]["approval"] = "APPROVAL-1"
        self.contract["relations"] = {"none": {"reason": " ", "approval": "APPROVAL-1"}}
        with self.assertRaisesRegex(GateError, "relations: none needs a reason and an approval"):
            self.admit()

    def test_declared_items_need_clauses(self):
        self.contract["surfaces"]["behavior"] = {"observed_at": "POST /orders response"}
        with self.assertRaisesRegex(GateError, "surface behavior has no clause"):
            self.admit()
        self.contract["surfaces"]["behavior"] = self.contract["surfaces"]["visual"]
        self.contract["conditions"]["retry"] = {}
        with self.assertRaisesRegex(GateError, "condition retry has no clause"):
            self.admit()
        self.contract["conditions"]["retry"] = self.contract["conditions"]["limits"]
        self.contract["surfaces"]["visual"] = {"observed_at": "confirmation page"}
        self.clause("visible", surface="visual")
        self.contract["relations"] = [{"id": "shown-total", "between": ["visual", "data"]}]
        with self.assertRaisesRegex(GateError, "relation shown-total has no clause"):
            self.admit()

    def test_clauses_cannot_use_what_is_declared_none(self):
        clause = self.contract["clauses"][0]
        for field, value, message in (
            ("surface", "visual", "surface visual is declared none"),
            ("conditions", ["normal", "retry"], "condition retry is declared none"),
            ("conditions", ["sunday"], "unknown condition 'sunday'"),
        ):
            with self.subTest(field=field, value=value):
                saved = clause[field]
                clause[field] = value
                with self.assertRaisesRegex(GateError, message):
                    self.admit()
                clause[field] = saved

    def test_clause_names_exactly_one_target_and_relations_name_two_live_surfaces(self):
        clause = self.contract["clauses"][0]
        clause["relation"] = "shown-total"
        with self.assertRaisesRegex(GateError, "exactly one surface or one relation"):
            self.admit()
        del clause["relation"]
        for between, message in (
            (["data", "data"], "two different surfaces"),
            (["data", "pixels"], "unknown surface 'pixels'"),
            (["data", "visual"], "surface visual is declared none"),
        ):
            with self.subTest(between=between):
                self.contract["relations"] = [{"id": "r", "between": between}]
                with self.assertRaisesRegex(GateError, message):
                    self.admit()

    def test_added_condition_needs_a_description(self):
        self.contract["conditions"]["leap_day"] = {}
        with self.assertRaisesRegex(GateError, "leap_day: an added condition needs a description"):
            self.admit()
