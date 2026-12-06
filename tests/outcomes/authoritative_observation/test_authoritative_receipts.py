"""Only independently observed state can prove a finite scoped executable predicate."""

import dataclasses
import hashlib
import json
import sqlite3
import sys
from datetime import UTC, datetime, timedelta
from pathlib import Path

from delivery_assurance.outcomes.authoritative_observation.authoritative_observation_domain import (
    DurableObservation,
    ExecutionIdentity,
    ObservationAuthority,
)
from delivery_assurance.outcomes.contract.contract_domain import admit, contract_lock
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
from delivery_assurance.platform.documents import GateError
from tests.outcomes.outcome_case import OutcomeTests

DIGEST = "sha256:" + "a" * 64
ADAPTER_DIGEST = "sha256:" + "b" * 64
PREDICATE_DIGEST = "sha256:" + "c" * 64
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
    return observation.after["result"] == "expected" and observation.before == {"count": 0}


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
)


class AuthoritativeReceiptTests(OutcomeTests):
    def prepare(self, variant="valid"):
        self.catalog["profile"] = PROFILE["id"]
        self.contract["clauses"][0]["domain"] = ["valid-order"]
        for proof in self.proofs.values():
            is_control = proof["mode"] == "negative-control"
            proof["requires"] = [CAPABILITY]
            if not is_control:
                proof["selector"] += "[correct]"
            proof["semantic"] = {
                "version": 1,
                "predicate": "correct-output",
                "predicate_digest": PREDICATE_DIGEST,
                "adapter": "sql-readback",
                "adapter_digest": ADAPTER_DIGEST,
                "case": "valid-order",
                "intervention": "wrong-result" if is_control else "none",
                "readback": True,
            }
        # Native code is intentionally not the authoritative oracle: it can report an
        # expected response while the durable row contains a different business result.
        positive = "wrong" if variant == "wrong-persisted" else "expected"
        negative = "expected" if variant == "unrelated-failure" else "wrong"
        fault = "unrelated" if variant == "unrelated-failure" else "wrong-result"
        prefix = f"positive={positive!r}\nnegative={negative!r}\nfault={fault!r}\n"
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
        db.execute("INSERT INTO orders VALUES (?, ?, ?, ?, ?, ?)", (
            invocation["entity"], result, intervention, invocation["operation"],
            invocation["correlation"], invocation["phase"],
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
            },
        }
        admitted = admit(loaded, inventory, contract_lock(loaded), {"version": 1, "open": []})
        return admitted, inventory

    def run_phase(  # noqa: PLR0913 — explicit negative-test variations.
        self, admission, phase, store, *, wrong_identity=False, stale=False, persisted=True
    ):
        source = self.root / "tests/test_orders.py"
        source_digest = "sha256:" + hashlib.sha256(source.read_bytes()).hexdigest()
        scope = PhaseScope(source_digest, "fixture-environment", phase)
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
                boundaries=("read",),
            )
            expected = ApprovedInput(
                "protected-fixture", DIGEST, input_digest, {"orders": source_digest}, execution
            )
            approved[scope, name] = expected
            launch = ExecutionInputs(
                scope.candidate,
                scope.environment,
                DIGEST,
                input_digest,
                expected.candidate_components,
            )
            with sqlite3.connect(self.root / "orders.db") as db:
                db.execute(
                    "CREATE TABLE IF NOT EXISTS orders (entity, result, fault, operation, correlation, phase)"
                )
                db.execute("DELETE FROM orders")
                before_count = db.execute("SELECT count(*) FROM orders").fetchone()[0]
            run = run_pytest_case(
                sys.executable, self.root, admission.proofs[name]["selector"], launch
            )
            # Read the actual persisted state through a separate SQLite connection after test exit.
            with sqlite3.connect(self.root / "orders.db") as db:
                entity, result, fault, operation, correlation, actual_phase = db.execute(
                    "SELECT entity, result, fault, operation, correlation, phase FROM orders"
                ).fetchone()
            identity = dataclasses.replace(
                execution,
                entity=entity,
                operation=operation,
                correlation=correlation,
                phase=actual_phase,
                input_digest="sha256:" + hashlib.sha256(invocation.read_bytes()).hexdigest(),
                intervention=fault,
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
                "facts": {"fault": fault},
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
                observation_authorities={("sql-readback", "correct-output"): AUTHORITY},
            ),
        )

    def test_proven_requires_actual_predicate_and_exact_finite_scope(self):
        admission, _ = self.prepare()
        scope, approved, resolver = self.run_phase(admission, "merge", self.root / "merge")
        result = verify_phase(admission, scope, resolver)
        self.assertEqual(result.verdict, "proven")
        score, _ = leaf_validator(
            admission,
            result.compiled[0],
            scope,
            resolver,
            self.root / "reports",
            None,
        )
        self.assertEqual(score, 1.0)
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
                {**inventory, "requirements": {"version": 1, "criteria": {}, "supersessions": {}}},
                contract_lock(admission),
                {"version": 1, "open": []},
            )
        self.contract["clauses"][0]["domain"].append("missing-case")
        with self.assertRaisesRegex(GateError, "incomplete finite domain"):
            self.admit(approved_profile=PROFILE)
