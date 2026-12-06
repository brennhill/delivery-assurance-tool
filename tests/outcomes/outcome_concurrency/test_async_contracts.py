"""Significant asynchronous contracts require invariants proved by native race and replay controls (bead dat-717)."""

import unittest

from delivery_assurance.outcomes.outcome_graph.outcome_graph_domain import (
    compile_outcomes,
)
from delivery_assurance.outcomes.phase_evidence.phase_evidence_domain import (
    evaluate_clause,
)
from delivery_assurance.platform.documents import GateError
from tests.outcomes.outcome_case import OutcomeTests


class ConcurrencyTests(OutcomeTests):
    def async_profile(self):
        import copy

        self.catalog["profile"] = "significant-async-v1"
        profile = {
            "version": 1,
            "id": "significant-async-v1",
            "phases": ["merge", "pre-release"],
            "obligations": {},
            "capabilities": {"native-test-v1": ["native-test-result-v1"]},
        }
        self.contract["significance"].append("asynchronous")
        roles = ("admission", "queue", "dispatch", "provider", "publication", "read")
        self.contract["boundaries"] = {role: role for role in roles}
        for proof in self.proofs.values():
            proof["observes"] = list(roles)
            proof["requires"] = ["native-test-result-v1"]
            if proof["mode"] == "positive":
                proof["selector"] += "[correct]"
        base = self.contract["clauses"][0]
        for clause_id, kind, selector in [
            *(("stale-" + role, "invariant", "test_race_" + role) for role in roles[:-1]),
            ("replay", "recovery", "test_replay"),
        ]:
            clause = copy.deepcopy(base)
            clause.update(id=clause_id, kind=kind)
            for phase, rows in clause["proofs"].items():
                name = clause_id + "-" + phase
                definition = copy.deepcopy(self.proofs[phase])
                definition["selector"] = f"tests/test_orders.py::{selector}[correct]"
                self.proofs[name] = definition
                rows[0]["proof"] = name
                bad = copy.deepcopy(self.proofs[phase + "-bad"])
                bad["selector"] = f"tests/test_orders.py::{selector}[wrong]"
                bad["control"]["against"] = name
                self.proofs[name + "-bad"] = bad
                control = next(row for row in clause["negative"] if row["against"] == phase)
                control.update(proof=name + "-bad", against=name)
            self.contract["clauses"].append(clause)
        self.contract["concurrency"] = {
            "roles": {role: role for role in roles},
            "lifecycle": {
                "initial": "queued",
                "states": {"queued": "accepted", "done": "published"},
                "transitions": [
                    {
                        "from": "queued",
                        "to": "done",
                        "role": "publication",
                        "condition": "exact version",
                    }
                ],
            },
            "witness": {
                "type": "FrozenOrderWitness",
                "identity": {"version": {"type": "Version", "meaning": "actual resource revision"}},
                "metadata": {"label": {"type": "str", "meaning": "display only"}},
            },
            "actual_use": {
                "roles": ["dispatch", "provider", "publication"],
                "condition": "validate actual version",
            },
            "publication": {
                "condition": "version equals witness",
                "transaction": "conditional update",
            },
            "resolver": "Order version owner",
            "interleavings": [
                {
                    "id": role,
                    "pause": role,
                    "resume": resume,
                    "mutate": "advance order version",
                    "persistence": "SQLite transaction with committed mutation",
                    "clause": "stale-" + role,
                }
                for role, resume in zip(roles[:-1], roles[1:])  # noqa: B905, RUF007 — ported fixture.
            ],
            "recovery": {"idempotency": "unique child key", "replay_clause": "replay"},
        }
        return profile

    def test_significant_async_contract_requires_invariant_and_native_bindings(self):
        import copy

        profile = self.async_profile()
        self.write(
            "tests/test_orders.py",
            "\n".join(
                '@pytest.mark.criterion("orders.SC1")\ndef ' + name + "():\n    assert True"
                for name in (
                    "test_order",
                    "test_replay",
                    *(
                        "test_race_" + role
                        for role in self.contract["concurrency"]["roles"]
                        if role != "read"
                    ),
                )
            )
            + "\n",
        )
        original = copy.deepcopy(self.contract)
        admission = self.admit(approved_profile=profile)
        self.assertIn("concurrency", admission.operations["orders.create"])
        from delivery_assurance.outcomes.contract.contract_domain import admit, contract_lock

        inventory = {
            "version": 1,
            "operations": {"orders.create": "orders"},
            "asynchronous_operations": ["orders.create"],
        }
        findings = {"version": 1, "open": []}
        admit(admission, inventory, contract_lock(admission), findings)
        with self.assertRaisesRegex(GateError, "protected asynchronous inventory"):
            admit(
                admission,
                {**inventory, "asynchronous_operations": []},
                contract_lock(admission),
                findings,
            )
        for description, mutate, expected in [
            ("missing contract", lambda c: c.pop("concurrency"), "lacks concurrency"),
            (
                "reused race clause",
                lambda c: c["concurrency"]["interleavings"][1].update(clause="stale-admission"),
                "independent assertion",
            ),
            (
                "missing role coverage",
                lambda c: c["concurrency"]["interleavings"].pop(0),
                "missing deterministic interleaving coverage",
            ),
            (
                "wrong witness",
                lambda c: c["concurrency"]["witness"]["metadata"].update(
                    c["concurrency"]["witness"]["identity"]
                ),
                "overlaps metadata",
            ),
            (
                "missing revalidation",
                lambda c: c["concurrency"]["actual_use"]["roles"].remove("publication"),
                "publication validation",
            ),
            (
                "missing conditional",
                lambda c: c["concurrency"]["publication"].pop("condition"),
                "missing fields",
            ),
            (
                "wrong replay",
                lambda c: c["concurrency"]["recovery"].update(replay_clause="deliver"),
                "race/replay clause",
            ),
        ]:
            with self.subTest(description=description):
                self.contract = copy.deepcopy(original)
                mutate(self.contract)
                with self.assertRaisesRegex(GateError, expected):
                    self.admit(approved_profile=profile)
        self.contract = original
        self.proofs["stale-admission-merge"]["requires"] = []
        with self.assertRaises(GateError):
            self.admit(approved_profile=profile)

    @unittest.skipUnless(__import__("importlib").util.find_spec("pytest"), "requires native pytest")
    def test_async_real_persistence_native_race_and_replay_controls(self):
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

        profile = self.async_profile()
        modules = """import sqlite3
from dataclasses import dataclass
import pytest

@dataclass(frozen=True)
class Witness:
    version: int

def create_store(path):
    db = sqlite3.connect(path)
    db.executescript('CREATE TABLE orders (version INTEGER, result TEXT); INSERT INTO orders VALUES (1, NULL); CREATE TABLE child (id INTEGER UNIQUE);')
    return db

@pytest.fixture
def race(request, tmp_path):
    db = create_store(tmp_path / 'store.db')
    witness = Witness(db.execute('SELECT version FROM orders').fetchone()[0])
    # Deterministic pause after capture, then another transaction commits an edit.
    with sqlite3.connect(tmp_path / 'store.db') as concurrent:
        concurrent.execute('UPDATE orders SET version=2')
    # Resume using the immutable witness; the bad variant omits the condition.
    sql = 'UPDATE orders SET result=? WHERE version=?' if not request.param else 'UPDATE orders SET result=?'
    with db:
        db.execute(sql, ('stale', witness.version) if not request.param else ('stale',))
    actual = db.execute('SELECT version, result FROM orders').fetchone()
    db.close()
    assert actual[0] == 2
    return actual

@pytest.fixture
def replay(request, tmp_path):
    db = create_store(tmp_path / 'replay.db')
    with db:
        db.execute('INSERT INTO child VALUES (1)')
    # Lost response, recovery with same identity, deliberately bad variant changes it.
    with db:
        db.execute('INSERT OR IGNORE INTO child VALUES (?)', (2 if request.param else 1,))
    count = db.execute('SELECT count(*) FROM child').fetchone()[0]
    db.close()
    return count
"""
        simple = '\n@pytest.mark.criterion("orders.SC1")\ndef test_order():\n    assert True\n'
        source = modules + simple
        for role in self.contract["concurrency"]["roles"]:
            if role != "read":
                source += f'\n@pytest.mark.criterion("orders.SC1")\n@pytest.mark.parametrize("race", [False, True], ids=["correct", "wrong"], indirect=True)\ndef test_race_{role}(race):\n    assert race == (2, None)\n'
        source += '\n@pytest.mark.criterion("orders.SC1")\n@pytest.mark.parametrize("replay", [False, True], ids=["correct", "wrong"], indirect=True)\ndef test_replay(replay):\n    assert replay == 1\n'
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
        for variant, oracle, expected in [
            ("strict", source, "pass"),
            (
                "wrong-accepted",
                source.replace("assert race == (2, None)", "assert race[0] == 2"),
                "fail",
            ),
        ]:
            self.write("tests/test_orders.py", oracle)
            admission = self.admit(approved_profile=profile)
            store = self.root / variant
            store.mkdir()
            for clause in ("stale-dispatch", "replay"):
                names = (clause + "-merge", clause + "-merge-bad")
                for name in names:
                    proof = admission.proofs[name]
                    run = run_pytest_case(sys.executable, self.root, proof["selector"], inputs)
                    issue_native_receipt(
                        admission,
                        name,
                        scope,
                        approved,
                        run,
                        self.root,
                        store,
                        variant + "-" + name,
                    )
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
                result = evaluate_clause(
                    admission,
                    "orders.create",
                    clause,
                    "merge",
                    "candidate",
                    "environment",
                    observations,
                )
                actual = {row.proof: row.outcome for row in observations}
                self.assertEqual(actual[names[0]], "pass")
                self.assertEqual(
                    actual[names[1]],
                    "pass" if clause == "stale-dispatch" and expected == "fail" else "fail",
                )
                self.assertEqual(result.verdict, "unproven")
