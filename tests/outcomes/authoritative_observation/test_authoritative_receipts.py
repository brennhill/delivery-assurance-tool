"""Only independently observed state can prove a finite scoped executable predicate."""

import dataclasses
import hashlib
import json
import sqlite3
import sys
from datetime import UTC, datetime, timedelta
from pathlib import Path

from delivery_assurance.gating.gate.gate_service import check_evaluation
from delivery_assurance.outcomes.authoritative_observation.authoritative_observation_domain import (
    DurableObservation,
    ExecutionIdentity,
    PredicateEvaluation,
)
from delivery_assurance.outcomes.authoritative_observation.authoritative_observation_service import (
    ApprovedCode,
    ObservationAuthority,
    executable_entrypoint,
)
from delivery_assurance.outcomes.contract.contract_domain import (
    admit,
    contract_lock,
    extension_lock,
    semantic_claims,
)
from delivery_assurance.outcomes.contract.contract_service import ProtectedExtensionValidator
from delivery_assurance.outcomes.native_receipt.gateways import native_pytest_observer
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
    complete,
    verify_phase,
)
from delivery_assurance.outcomes.phase_evidence.phase_evidence_service import (
    ProtectedFileEvidence,
    leaf_validator,
)
from delivery_assurance.platform.digests import file_digest, input_digest
from delivery_assurance.platform.documents import GateError
from tests.outcomes.outcome_case import OutcomeTests

DIGEST = "sha256:" + "a" * 64
CODE = ApprovedCode(Path(__file__).parent, (Path(__file__).name,))
ADAPTER_DIGEST = PREDICATE_DIGEST = input_digest(CODE.root, CODE.inputs)


def input_digest_for_case():
    return input_digest(CODE.root, CODE.inputs)


PROFILE = {
    "version": 1,
    "id": "observed-order-v1",
    "phases": ["merge", "pre-release"],
    "obligations": {"result": {"kind": "outcome", "boundary": "read", "capability": CAPABILITY}},
    "capabilities": {"native-test-v1": [CAPABILITY]},
}


def read_observation(artifacts):
    # This is a controller-owned decoder of independently captured durable readback,
    # not a reader of native pytest output.
    row = json.loads(Path(artifacts["observation-readback"]).read_text())
    identity = ExecutionIdentity(
        **{**row["identity"], "boundaries": tuple(row["identity"]["boundaries"])}
    )
    return DurableObservation(
        identity,
        datetime.fromisoformat(row["observed_at"]),
        row["completed"],
        row["persisted"],
        row["before"],
        row["after"],
        row["facts"],
    )


def evaluate_order(observation):
    return PredicateEvaluation(
        observation.after["result"] == "expected" and observation.before == {"count": 0},
        "durable outcome plus prior cardinality",
    )


def verify_case(observation, definition_digest):
    return (
        definition_digest == PREDICATE_DIGEST
        and observation.before == {"count": 0}
        and observation.after["order_id"] == "order-1"
        and len(observation.facts["events"]) == observation.facts["event_count"]
    )


def evaluate_temporal(observation):
    return observation.facts["events"] == ["created", "published"]


def verify_temporal_intervention(positive, negative):
    return (
        positive.before == negative.before
        and positive.facts["fault"] == "none"
        and negative.facts["fault"] == "reordered"
    )


def verify_intervention(positive, negative):
    # Compare observed target intervention and equivalent unaffected conditions.
    return (
        positive.before == negative.before
        and positive.after["order_id"] == negative.after["order_id"]
        and positive.facts["fault"] == "none"
        and negative.facts["fault"] == "wrong-result"
    )


AUTHORITY = ObservationAuthority(
    "sql-readback",
    ADAPTER_DIGEST,
    "correct-output",
    PREDICATE_DIGEST,
    read_observation,
    evaluate_order,
    verify_intervention,
    CODE,
    CODE,
    {"valid-order": CODE},
    verify_case,
)

TEMPORAL_AUTHORITY = dataclasses.replace(
    AUTHORITY,
    predicate="publication-order",
    evaluate=evaluate_temporal,
    verify_control=verify_temporal_intervention,
)


def reader_error(_artifacts):
    raise RuntimeError("fixture observation unavailable")


def invalid_reader(_artifacts):
    return None


def predicate_error(_observation):
    raise RuntimeError("fixture predicate unavailable")


def invalid_predicate(_observation):
    return 1


def reject_case(_observation, _digest):
    return False


def control_error(_positive, _negative):
    raise RuntimeError("fixture control unavailable")


ERROR_AUTHORITIES = {
    "reader-error": dataclasses.replace(AUTHORITY, read=reader_error),
    "invalid-reader": dataclasses.replace(AUTHORITY, read=invalid_reader),
    "predicate-error": dataclasses.replace(AUTHORITY, evaluate=predicate_error),
    "invalid-predicate": dataclasses.replace(AUTHORITY, evaluate=invalid_predicate),
    "case-rejected": dataclasses.replace(AUTHORITY, verify_case=reject_case),
    "control-error": dataclasses.replace(AUTHORITY, verify_control=control_error),
}


class AuthoritativeReceiptTests(OutcomeTests):
    def prepare(self, variant="valid", *, permit_input_changes=True, coverage="enumerated"):
        authority = (
            TEMPORAL_AUTHORITY
            if variant == "temporal"
            else ERROR_AUTHORITIES.get(variant, AUTHORITY)
        )
        self.authority = authority
        self.catalog["profile"] = PROFILE["id"]
        self.contract["clauses"][0]["domain"] = ["valid-order"]
        for proof in self.proofs.values():
            is_control = proof["mode"] == "negative-control"
            proof["requires"] = [CAPABILITY]
            if not is_control and not proof["selector"].endswith("[correct]"):
                proof["selector"] += "[correct]"
            proof["semantic"] = {
                "version": 1,
                "predicate": authority.predicate,
                "predicate_digest": PREDICATE_DIGEST,
                "adapter": "sql-readback",
                "adapter_digest": ADAPTER_DIGEST,
                "case": "valid-order",
                "intervention": ("reordered" if variant == "temporal" else "wrong-result")
                if is_control
                else "none",
                "readback": True,
                "case_definition_digest": PREDICATE_DIGEST,
                "coverage": coverage,
                "control_changes": ["input_digest"] if is_control and permit_input_changes else [],
                "predicate_entrypoint": executable_entrypoint(authority.evaluate),
                "adapter_entrypoint": executable_entrypoint(authority.read),
                "case_entrypoint": executable_entrypoint(authority.verify_case),
                "control_entrypoint": executable_entrypoint(authority.verify_control),
            }
        # Native code is intentionally not the authoritative oracle: it can report an
        # expected response while the durable row contains a different business result.
        positive = "wrong" if variant == "wrong-persisted" else "expected"
        negative = "expected" if variant == "unrelated-failure" else "wrong"
        fault = (
            "unrelated"
            if variant == "unrelated-failure"
            else "reordered"
            if variant == "temporal"
            else "wrong-result"
        )
        prefix = f"positive={positive!r}\nnegative={negative!r}\nfault={fault!r}\ntemporal={variant == 'temporal'!r}\n"
        body = """
import sqlite3
import json
from pathlib import Path
import pytest

@pytest.mark.criterion("orders.SC1")
@pytest.mark.parametrize("control", [False, True], ids=["correct", "wrong"])
def test_order(control):
    result = negative if control else positive
    intervention = fault if control else "none"
    invocation = json.loads(Path("invocation.json").read_text())
    with sqlite3.connect("orders.db") as db:
        db.execute("DELETE FROM orders")
        db.execute("DELETE FROM events")
        events = ["published", "created"] if temporal and control else ["created", "published"]
        db.executemany("INSERT INTO events VALUES (?, ?)", enumerate(events))
        db.execute("INSERT INTO orders VALUES (?, ?, ?, ?, ?, ?, ?)", (
            invocation["entity"], result, intervention, invocation["operation"],
            invocation["correlation"], invocation["phase"], invocation["case"],
        ))
    # A successful response projection can disagree with the persisted effect.
    response = "wrong" if control else "expected"
    assert response == "expected"
"""
        self.write("tests/test_orders.py", prefix + body)
        loaded = self.admit(approved_profile=PROFILE)
        inventory = {
            "version": 1,
            "operations": {"orders.create": "orders"},
            "requirements": {
                "version": 1,
                "criteria": loaded.criterion_digests,
                "supersessions": {},
                "claims": semantic_claims(loaded),
            },
        }
        admitted = admit(loaded, inventory, contract_lock(loaded), {"version": 1, "open": []})
        return admitted, inventory

    def run_phase(  # noqa: PLR0913 — explicit negative-test variations.
        self,
        admission,
        phase,
        store,
        *,
        wrong_identity=False,
        stale=False,
        persisted=True,
        extension_validators=None,
    ):
        source = self.root / "tests/test_orders.py"
        source_digest = "sha256:" + hashlib.sha256(source.read_bytes()).hexdigest()
        environment = (
            "fixture:"
            + hashlib.sha256(str((self.root / "orders.db").resolve()).encode()).hexdigest()
        )
        scope = PhaseScope(source_digest, environment, phase)
        native_adapter_digest = file_digest(Path(native_pytest_observer.__file__))
        approved = {}
        store.mkdir()
        for name in (phase, phase + "-bad"):
            semantic = admission.proofs[name]["semantic"]
            invocation = self.root / "invocation.json"
            invocation.write_text(
                json.dumps(
                    {
                        "entity": "other" if wrong_identity else "order-1",
                        "operation": "orders.create",
                        "correlation": name,
                        "phase": phase,
                        "case": semantic["case"],
                    }
                )
            )
            input_digest = "sha256:" + hashlib.sha256(invocation.read_bytes()).hexdigest()
            execution = ExecutionIdentity(
                run_id=name,
                candidate=source_digest,
                candidate_components={"orders": source_digest},
                environment=scope.environment,
                phase=phase,
                input_digest=input_digest,
                deployment=source_digest,
                operation="orders.create",
                entity="order-1",
                correlation=name,
                case=semantic["case"],
                intervention=semantic["intervention"],
                case_definition_digest=semantic["case_definition_digest"],
                coverage=semantic["coverage"],
                boundaries=("read",),
            )
            expected = ApprovedInput(
                "protected-fixture",
                native_adapter_digest,
                input_digest,
                {"orders": source_digest},
                execution,
            )
            approved[scope, name] = expected
            launch = ExecutionInputs(
                scope.candidate,
                scope.environment,
                native_adapter_digest,
                input_digest,
                expected.candidate_components,
            )
            with sqlite3.connect(self.root / "orders.db") as db:
                db.execute(
                    "CREATE TABLE IF NOT EXISTS orders (entity, result, fault, operation, correlation, phase, domain_case)"
                )
                db.execute("CREATE TABLE IF NOT EXISTS events (ordinal INTEGER, event)")
                db.execute("DELETE FROM events")
                db.execute("DELETE FROM orders")
                before_count = db.execute("SELECT count(*) FROM orders").fetchone()[0]
            run = run_pytest_case(
                sys.executable, self.root, admission.proofs[name]["selector"], launch
            )
            # Read the actual persisted state through a separate SQLite connection after test exit.
            with sqlite3.connect(self.root / "orders.db") as db:
                entity, result, fault, operation, correlation, actual_phase, actual_case = (
                    db.execute(
                        "SELECT entity, result, fault, operation, correlation, phase, domain_case FROM orders"
                    ).fetchone()
                )
                events = [row[0] for row in db.execute("SELECT event FROM events ORDER BY ordinal")]
                event_count = db.execute("SELECT count(*) FROM events").fetchone()[0]
                database_path = db.execute("PRAGMA database_list").fetchone()[2]
            # Independently measure the fixture's actual code, database environment,
            # input manifest and persisted run/operation identity after execution.
            actual_digest = file_digest(source)
            actual_environment = (
                "fixture:" + hashlib.sha256(str(Path(database_path).resolve()).encode()).hexdigest()
            )
            identity = ExecutionIdentity(
                run_id=correlation,
                candidate=actual_digest,
                candidate_components={"orders": actual_digest},
                environment=actual_environment,
                phase=actual_phase,
                input_digest=file_digest(invocation),
                deployment=actual_digest,
                operation=operation,
                entity=entity,
                correlation=correlation,
                case=actual_case,
                intervention=fault,
                case_definition_digest=input_digest_for_case(),
                coverage=semantic["coverage"],
                boundaries=("read",),
            )
            observation = {
                "identity": dataclasses.asdict(identity),
                "observed_at": (
                    datetime.now(UTC) - timedelta(minutes=5) if stale else datetime.now(UTC)
                ).isoformat(),
                "completed": True,
                "persisted": persisted,
                "before": {"count": before_count},
                "after": {"order_id": entity, "result": result},
                "facts": {"fault": fault, "events": events, "event_count": event_count},
            }
            issue_native_receipt(
                admission,
                name,
                scope,
                expected,
                run,
                self.root,
                store,
                name,
                authoritative_artifacts={"observation-readback": json.dumps(observation).encode()},
                extension_validators=extension_validators,
            )
        return (
            scope,
            approved,
            ProtectedFileEvidence(
                admission,
                store,
                approved,
                60,
                lambda: datetime.now(UTC),
                capability_validators={CAPABILITY: verify_native_capability},
                observation_authorities={
                    ("sql-readback", self.authority.predicate): self.authority
                },
            ),
        )

    def test_proven_requires_actual_predicate_and_exact_finite_scope(self):
        admission, _ = self.prepare()
        scope, approved, resolver = self.run_phase(admission, "merge", self.root / "merge")
        result = verify_phase(admission, scope, resolver)
        self.assertEqual(result.verdict, "proven")
        results_path = self.root / "results.jsonl"
        score, _ = leaf_validator(
            admission,
            result.compiled[0],
            scope,
            resolver,
            self.root / "reports",
            results_path,
        )
        self.assertEqual(score, 1.0)
        row = json.loads(results_path.read_text())
        scores = [{"id": row["id"], "score": 1, "origin": "Validator"}]
        gate_scope = {key: row[key] for key in ("candidate", "environment", "fingerprint")}
        self.assertEqual(check_evaluation(scores, [row], gate_scope)[0], 0)
        wrong = {**row, "evidence_digest": DIGEST}
        self.assertEqual(check_evaluation(scores, [wrong], gate_scope)[0], 2)
        self.assertEqual(
            verify_phase(
                dataclasses.replace(admission, full_inventory=False), scope, resolver
            ).verdict,
            "unproven",
        )
        self.assertEqual(
            verify_phase(
                dataclasses.replace(admission, semantic_coverage=False), scope, resolver
            ).verdict,
            "unproven",
        )
        other = dataclasses.replace(scope, candidate="another")
        self.assertEqual(verify_phase(admission, other, resolver).verdict, "unproven")
        unregistered = ProtectedFileEvidence(
            admission,
            self.root / "merge",
            approved,
            60,
            lambda: datetime.now(UTC),
            capability_validators={CAPABILITY: verify_native_capability},
        )
        self.assertEqual(verify_phase(admission, scope, unregistered).verdict, "unproven")
        second_scope, _, second_resolver = self.run_phase(
            admission, "pre-release", self.root / "release"
        )
        second = verify_phase(admission, second_scope, second_resolver)
        environments = {"merge": scope.environment, "pre-release": second_scope.environment}
        self.assertEqual(
            complete(admission, scope.candidate, environments, [result, second]), "incomplete"
        )
        self.assertEqual(
            complete(
                admission,
                scope.candidate,
                environments,
                [result, second],
                trusted={"merge": resolver, "pre-release": second_resolver},
            ),
            "pass",
        )

    def test_wrong_persisted_output_is_contradicted_despite_native_pass(self):
        admission, _ = self.prepare("wrong-persisted")
        scope, _, resolver = self.run_phase(admission, "merge", self.root / "wrong")
        result = verify_phase(admission, scope, resolver)
        self.assertEqual(result.verdict, "contradicted")
        self.assertIn("positive predicate contradicted", result.reports[0].contradictions[0])
        bad = (
            self.root
            / "wrong"
            / ProtectedFileEvidence.receipt_name("merge-bad", scope, "merge-bad")
        )
        bad.unlink()
        partial = verify_phase(admission, scope, resolver)
        self.assertEqual(partial.verdict, "contradicted")
        self.assertTrue(partial.reports[0].issues)

    def test_unrelated_failure_is_not_a_target_control(self):
        admission, _ = self.prepare("unrelated-failure")
        scope, _, resolver = self.run_phase(admission, "merge", self.root / "unrelated")
        self.assertEqual(verify_phase(admission, scope, resolver).verdict, "unproven")

    def test_stale_wrong_identity_or_missing_readback_are_unproven(self):
        admission, _ = self.prepare()
        for changes in ({"wrong_identity": True}, {"stale": True}, {"persisted": False}):
            name = next(iter(changes))
            with self.subTest(name=name):
                scope, _, resolver = self.run_phase(admission, "merge", self.root / name, **changes)
                self.assertEqual(verify_phase(admission, scope, resolver).verdict, "unproven")

    def test_coverage_must_be_complete_and_independently_approved(self):
        admission, inventory = self.prepare()
        with self.assertRaisesRegex(GateError, "requirements snapshot"):
            admit(
                admission,
                {
                    **inventory,
                    "requirements": {
                        "version": 1,
                        "criteria": {},
                        "supersessions": {},
                        "claims": {},
                    },
                },
                contract_lock(admission),
                {"version": 1, "open": []},
            )
        self.contract["clauses"][0]["domain"].append("missing-case")
        with self.assertRaisesRegex(GateError, "incomplete finite domain"):
            self.admit(approved_profile=PROFILE)

    def test_temporal_property_uses_same_generic_observation_api(self):
        admission, _ = self.prepare("temporal")
        scope, _, resolver = self.run_phase(admission, "merge", self.root / "temporal")
        result = verify_phase(admission, scope, resolver)
        self.assertEqual(result.verdict, "proven")
        self.assertEqual(result.reports[0].predicates[0].predicate, "publication-order")
        self.assertTrue(result.reports[0].controls[0].matched)

    def test_noncomparable_control_and_sampled_scope_stay_unproven(self):
        for changes in ({"permit_input_changes": False}, {"coverage": "sampled"}):
            name = next(iter(changes))
            admission, _ = self.prepare(**changes)
            scope, _, resolver = self.run_phase(admission, "merge", self.root / name)
            result = verify_phase(admission, scope, resolver)
            self.assertEqual(result.verdict, "unproven")
            if name == "permit_input_changes":
                self.assertFalse(result.reports[0].controls[0].matched)
                self.assertIn("input_digest", result.reports[0].controls[0].actual_changes)

    def test_new_generation_cannot_reuse_old_receipt_and_entrypoint_must_match(self):
        admission, _ = self.prepare()
        scope, approved, resolver = self.run_phase(admission, "merge", self.root / "base")
        key = scope, "merge"
        old = approved[key]
        new_inputs = {
            **approved,
            key: dataclasses.replace(
                old, execution=dataclasses.replace(old.execution, run_id="next-generation")
            ),
        }
        replacement = ProtectedFileEvidence(
            admission,
            self.root / "base",
            new_inputs,
            60,
            lambda: datetime.now(UTC),
            capability_validators={CAPABILITY: verify_native_capability},
            observation_authorities={("sql-readback", "correct-output"): AUTHORITY},
        )
        self.assertEqual(verify_phase(admission, scope, replacement).verdict, "unproven")
        resolver.observation_authorities[("sql-readback", "correct-output")] = dataclasses.replace(
            AUTHORITY, evaluate=evaluate_temporal
        )
        result = verify_phase(admission, scope, resolver)
        self.assertEqual(result.verdict, "unproven")
        self.assertIn("entrypoint", result.reports[0].issues[0].reason)

    def test_reviewed_claims_and_supersessions_are_exact(self):
        admission, inventory = self.prepare()
        with self.assertRaisesRegex(GateError, "atomic claim"):
            admit(
                admission,
                {**inventory, "requirements": {**inventory["requirements"], "claims": {}}},
                contract_lock(admission),
                {"version": 1, "open": []},
            )
        old = "orders.SC2"
        decision = {
            "record": "https://example.invalid/review/7",
            "approver": "reviewer",
            "date": "2026-01-01",
            "review": "2099-01-01",
        }
        history = dataclasses.replace(
            admission,
            criterion_digests={**admission.criterion_digests, old: DIGEST},
            decided_criteria={old: decision},
        )
        superseded = {
            **inventory,
            "requirements": {
                **inventory["requirements"],
                "criteria": history.criterion_digests,
                "supersessions": {
                    old: {
                        "replacement": "orders.SC1",
                        "approval": decision["record"],
                        "reason": "atomic replacement",
                    }
                },
            },
        }
        self.assertTrue(
            admit(
                history, superseded, contract_lock(history), {"version": 1, "open": []}
            ).semantic_coverage
        )
        expired = dataclasses.replace(
            history, decided_criteria={old: {**decision, "review": "2020-01-01"}}
        )
        with self.assertRaisesRegex(GateError, "review expired"):
            admit(expired, superseded, contract_lock(expired), {"version": 1, "open": []})
        self.assertFalse(
            admit(
                admission,
                {"version": 1, "operations": inventory["operations"]},
                contract_lock(admission),
                {"version": 1, "open": []},
            ).semantic_coverage
        )

    def test_unknown_reasons_for_application_adapters(self):
        for name, reason in (
            ("reader-error", "reader did not complete"),
            ("invalid-reader", "invalid authoritative observation type"),
            ("predicate-error", "predicate did not complete"),
            ("invalid-predicate", "no exact boolean"),
            ("case-rejected", "case membership"),
            ("control-error", "control verifier did not complete"),
        ):
            with self.subTest(name=name):
                admission, _ = self.prepare(name)
                scope, _, resolver = self.run_phase(admission, "merge", self.root / name)
                result = verify_phase(admission, scope, resolver)
                self.assertEqual(result.verdict, "unproven")
                self.assertIn(reason, " ".join(result.reports[0].incomplete))

    def test_fresh_completion_revalidates_exact_protected_extension(self):
        base, inventory = self.prepare()
        namespace = "project/v1"
        inventory["extensions"] = {namespace: {"criterion": "orders.SC1"}}
        findings = {"version": 1, "open": []}

        valid = [True]

        def validate(raw, core):
            if not valid[0]:
                raise ValueError("approval no longer current")
            self.assertTrue(core.semantic_coverage)
            self.assertEqual(core.approved_requirements, inventory["requirements"])
            return {"criterion": raw["criterion"], "operation": "orders.create"}

        validators = {namespace: ProtectedExtensionValidator(validate, CODE, PREDICATE_DIGEST)}
        lock = contract_lock(base, extension_digests=extension_lock(base, inventory, validators))
        admission = admit(base, inventory, lock, findings, extension_validators=validators)
        scope, _, resolver = self.run_phase(
            admission, "merge", self.root / "extension-merge", extension_validators=validators
        )
        released, _, release_resolver = self.run_phase(
            admission,
            "pre-release",
            self.root / "extension-release",
            extension_validators=validators,
        )
        reports = [
            verify_phase(admission, scope, resolver, extension_validators=validators),
            verify_phase(admission, released, release_resolver, extension_validators=validators),
        ]
        self.assertTrue(all(report.verdict == "proven" for report in reports))
        self.assertEqual(verify_phase(admission, scope, resolver).verdict, "unproven")
        leaf = reports[0].compiled[0]
        valid[0] = False
        self.assertEqual(
            verify_phase(admission, scope, resolver, extension_validators=validators).verdict,
            "unproven",
        )
        score, _ = leaf_validator(
            admission,
            leaf,
            scope,
            resolver,
            self.root / "stale-leaf",
            None,
            extension_validators=validators,
        )
        self.assertEqual(score, 0.0)
        with self.assertRaises(GateError):
            self.run_phase(
                admission, "merge", self.root / "stale-issuance", extension_validators=validators
            )
        valid[0] = True
        self.assertEqual(
            verify_phase(admission, scope, resolver, extension_validators=validators).verdict,
            "proven",
        )
        environments = {"merge": scope.environment, "pre-release": released.environment}
        trusted = {"merge": resolver, "pre-release": release_resolver}
        self.assertEqual(
            complete(admission, scope.candidate, environments, reports, trusted=trusted),
            "incomplete",
        )
        self.assertEqual(
            complete(
                admission,
                scope.candidate,
                environments,
                reports,
                trusted=trusted,
                extension_validators=validators,
            ),
            "pass",
        )
        changed = {
            namespace: ProtectedExtensionValidator(
                lambda raw, _core: {"criterion": raw["criterion"], "operation": "orders.create"},
                CODE,
                PREDICATE_DIGEST,
            )
        }
        self.assertEqual(
            complete(
                admission,
                scope.candidate,
                environments,
                reports,
                trusted=trusted,
                extension_validators=changed,
            ),
            "incomplete",
        )
        receipt_path = (
            self.root
            / "extension-merge"
            / ProtectedFileEvidence.receipt_name("merge", scope, "merge")
        )
        receipt = json.loads(receipt_path.read_text())
        self.assertEqual(receipt["inventory_extensions"], admission.extension_digests)
        del receipt["inventory_extensions"]
        receipt_path.write_text(json.dumps(receipt))
        self.assertEqual(
            verify_phase(admission, scope, resolver, extension_validators=validators).verdict,
            "unproven",
        )
        admission.inventory_extensions[namespace].declared["criterion"] = "changed.SC1"
        self.assertEqual(
            complete(
                admission,
                scope.candidate,
                environments,
                reports,
                trusted=trusted,
                extension_validators=validators,
            ),
            "incomplete",
        )
