"""Compile admitted outcome clauses into deterministic TSF leaves and policy entries."""

import json
import re
from collections.abc import Iterable
from dataclasses import dataclass

from delivery_assurance.outcomes.contract.contract_domain import (
    Admission,
    validate_extension_identity,
)
from delivery_assurance.outcomes.outcome_declaration.outcome_declaration_domain import (
    Declaration,
    outcome_digest,
    require,
    versioned,
)
from delivery_assurance.traceability.criterion.criterion_service import CLAIM_PREFIX, item_name

LEAF_PREFIX = "OUTEVAL-"
OUTCOME_ITEM_MARKER = "generated-by: delivery-assurance outcomes"
MAX_LEAF_STEM = 120


@dataclass(frozen=True)
class CompiledLeaf:
    id: str
    owner: str
    operation: str
    clause: str
    decision: str
    fingerprint: str
    criterion_claims: tuple[str, ...]


def _leaf(
    admission: Admission, operation: str, contract: Declaration, clause: Declaration, decision: str
) -> CompiledLeaf:
    key = [operation, clause["id"], decision]
    stem = re.sub(r"[^A-Z0-9]+", "_", "-".join(key).upper())[:MAX_LEAF_STEM]
    leaf_id = f"{LEAF_PREFIX}{stem}-{outcome_digest(key, 'leaf-id')[-16:].upper()}"
    controls = [
        item
        for item in clause["negative"]
        if admission.proofs[item["proof"]]["decision"] == decision
    ]
    references = sorted({item["proof"] for item in clause["proofs"][decision] + controls})
    fingerprint = outcome_digest(
        {
            "key": key,
            "contract": contract,
            "proofs": {proof: admission.definition_digests[proof] for proof in references},
            "criteria": {
                criterion: admission.criterion_digests[criterion]
                for criterion in clause["criteria"]
            },
            "profile": admission.profile_digest,
            **({"extensions": admission.extension_digests} if admission.extension_digests else {}),
            **(
                {"requirements": admission.requirements_digest}
                if admission.requirements_digest
                else {}
            ),
        },
        "leaf",
    )
    return CompiledLeaf(
        leaf_id,
        contract["owner"],
        operation,
        clause["id"],
        decision,
        fingerprint,
        tuple(item_name(CLAIM_PREFIX, criterion) for criterion in sorted(clause["criteria"])),
    )


def compile_outcomes(admission: Admission, decision: str) -> tuple[CompiledLeaf, ...]:
    """Build a deterministic graph delta; the protected controller owns publication."""
    validate_extension_identity(admission)
    require(not admission.missing_selectors, "unresolved native definitions")
    require(decision in admission.phases, "unknown decision")
    require(bool(admission.operations), "no enrolled operations selected")
    leaves = [
        _leaf(admission, operation, contract, clause, decision)
        for operation, contract in sorted(admission.operations.items())
        for clause in sorted(contract["clauses"], key=lambda row: row["id"])
    ]
    require(len({leaf.id for leaf in leaves}) == len(leaves), "outcome leaf ID collision")
    return tuple(leaves)


def leaf_clause(admission: Admission, leaf: CompiledLeaf) -> Declaration:
    """Return the admitted clause a compiled leaf evaluates."""
    clauses: list[Declaration] = admission.operations[leaf.operation]["clauses"]
    return next(row for row in clauses if row["id"] == leaf.clause)


def graph_preview(admission: Admission, decision: str) -> dict[str, Declaration]:
    """Render owner-scoped TSF leaves and link declarations for protected authoring."""
    result = {}
    for leaf in compile_outcomes(admission, decision):
        clause = leaf_clause(admission, leaf)
        configuration = {
            "id": leaf.id,
            "operation": leaf.operation,
            "clause": leaf.clause,
            "decision": leaf.decision,
            "fingerprint": leaf.fingerprint,
        }
        text = (
            f"---\nnormative: true\n{OUTCOME_ITEM_MARKER}\n"
            "evidence:\n    type: outcome_evidence\n    configuration:\n"
            + "".join(
                f"        {key}: {json.dumps(value)}\n" for key, value in configuration.items()
            )
            + "---\n\n"
            + clause["expect"]
            + "\n"
        )
        result[leaf.id] = {
            "owner": leaf.owner,
            "item": text,
            "parents": leaf.criterion_claims,
            "fingerprint": leaf.fingerprint,
        }
    return result


def owner_preview(admission: Admission, owner: str, decision: str) -> dict[str, Declaration]:
    """Return the preview items of one owner, refusing an owner without outcome leaves."""
    desired = {
        key: value
        for key, value in graph_preview(admission, decision).items()
        if value["owner"] == owner
    }
    require(bool(desired), f"no outcome leaves for owner {owner}")
    return desired


def policy_delta(policy: object, leaves: Iterable[CompiledLeaf], decision: str) -> Declaration:
    """Add this graph's admitted leaf IDs without replacing any existing evaluations.

    Removal/retirement requires a protected baseline and is not supported here.
    """
    current = versioned(policy, ("decisions",))
    require(isinstance(current["decisions"], dict), "invalid policy decisions")
    result: Declaration = json.loads(json.dumps(current))
    entries = result["decisions"].setdefault(decision, {})
    require(isinstance(entries, dict), "invalid policy decision")
    desired = {leaf.id: leaf.fingerprint for leaf in leaves if leaf.decision == decision}
    existing = {key for key in entries if key.startswith(LEAF_PREFIX)}
    require(existing <= desired.keys(), "outcome retirement requires protected approval")
    # A mismatch is intentionally not overwritten: controller must approve a new snapshot.
    require(
        all(entries[key] == desired[key] for key in existing),
        "outcome definition differs from protected policy",
    )
    entries.update(desired)
    return result
