"""Concurrency invariants of a significant asynchronous operation and their native proofs.

The declaration is not runtime evidence. The native receipt verifier must observe the approved
assertion and its deliberately failing control.
"""

from collections.abc import Collection

from delivery_assurance.outcomes.native_receipt.native_receipt_domain import CAPABILITY
from delivery_assurance.outcomes.outcome_declaration.outcome_declaration_domain import (
    Declaration,
    ident,
    identifiers,
    mapping,
    named,
    prose,
    require,
)

ASYNC_ROLES = ("admission", "queue", "dispatch", "provider", "publication", "read")
REQUIRED_ASYNC_ROLES = ("admission", "dispatch")
INTERLEAVING_KINDS = frozenset({"invariant", "identity", "preservation"})
REPLAY_KINDS = frozenset({"recovery"})


def async_boundaries(roles: object, contract: Declaration) -> dict[str, str]:
    """Map each applicable asynchronous role to a declared boundary."""
    boundaries = {}
    for role, value in mapping(roles, ASYNC_ROLES).items():
        if isinstance(value, dict):
            mapping(value, ("not_applicable",))
            prose(value["not_applicable"])
            require(role not in REQUIRED_ASYNC_ROLES, f"{role}: required async boundary")
        else:
            require(ident(value) in contract["boundaries"], f"{role}: unknown async boundary")
            boundaries[role] = value
    return boundaries


def _reachable(initial: str, successors: dict[str, set[str]]) -> set[str]:
    reached = {initial}
    pending = [initial]
    while pending:
        targets = successors[pending.pop()] - reached
        reached.update(targets)
        pending.extend(targets)
    return reached


def validate_lifecycle(raw: object, boundaries: dict[str, str]) -> None:
    """Require known states and roles, unique transitions and every state reachable."""
    lifecycle = mapping(raw, ("initial", "states", "transitions"))
    states = named(lifecycle["states"])
    for description in states.values():
        prose(description)
    require(ident(lifecycle["initial"]) in states, "unknown initial state")
    require(
        isinstance(lifecycle["transitions"], list) and lifecycle["transitions"],
        "missing async transitions",
    )
    transitions = set()
    successors: dict[str, set[str]] = {state: set() for state in states}
    for transition in lifecycle["transitions"]:
        mapping(transition, ("from", "to", "role", "condition"))
        source, target, role = (ident(transition[key]) for key in ("from", "to", "role"))
        require(
            source in states and target in states and role in boundaries,
            "unknown transition state or role",
        )
        prose(transition["condition"])
        require((source, target, role) not in transitions, "duplicate async transition")
        transitions.add((source, target, role))
        successors[source].add(target)
    require(
        _reachable(lifecycle["initial"], successors) == states.keys(),
        "unreachable async lifecycle state",
    )


def validate_witness(raw: object) -> None:
    """Require a typed witness whose identity fields are distinct from display metadata."""
    witness = mapping(raw, ("type", "identity", "metadata"))
    prose(witness["type"])
    identity = named(witness["identity"])
    require(isinstance(witness["metadata"], dict), "invalid witness metadata")
    require(not identity.keys() & witness["metadata"].keys(), "witness identity overlaps metadata")
    for field, definition in (*identity.items(), *witness["metadata"].items()):
        ident(field)
        mapping(definition, ("type", "meaning"))
        prose(definition["type"])
        prose(definition["meaning"])


def validate_actual_use(raw: Declaration, boundaries: dict[str, str]) -> None:
    """Require revalidation at dispatch, the provider and conditional publication."""
    actual_use = mapping(raw["actual_use"], ("roles", "condition"))
    uses = identifiers(actual_use["roles"])
    require(
        set(uses) <= boundaries.keys() and "dispatch" in uses,
        "missing actual-use dispatch validation",
    )
    require(
        "provider" not in boundaries or "provider" in uses,
        "missing actual-use provider validation",
    )
    prose(actual_use["condition"])
    publication = raw["publication"]
    if "publication" in boundaries:
        mapping(publication, ("condition", "transaction"))
        prose(publication["condition"])
        prose(publication["transaction"])
        require("publication" in uses, "missing actual-use publication validation")
    else:
        mapping(publication, ("not_applicable",))
        prose(publication["not_applicable"])
    prose(raw["resolver"])


def _race_clause(  # noqa: PLR0913, PLR0917 — one binding rule over the validated contract parts.
    clause_id: object,
    roles: tuple[str, ...],
    kinds: Collection[str],
    boundaries: dict[str, str],
    clauses: dict[str, Declaration],
    proofs: dict[str, Declaration],
    claimed_selectors: dict[tuple[str, str, str], str],
) -> None:
    """Require an independent native proof of the clause at every interleaving boundary."""
    key = ident(clause_id)
    require(key in clauses, "unknown race/replay clause")
    clause = clauses[key]
    require(clause["kind"] in kinds, "race/replay clause must assert an invariant or recovery")
    for rows in (*clause["proofs"].values(), clause["negative"]):
        for binding_row in rows:
            proof = proofs[binding_row["proof"]]
            require(
                {boundaries[role] for role in roles} <= set(proof["observes"]),
                f"{key}: proof misses actual interleaving boundary",
            )
            require(
                CAPABILITY in proof.get("requires", ()),
                f"{key}: race/replay proof lacks verified native test capability",
            )
            selector = (proof["decision"], proof["adapter"], proof["selector"])
            require(
                claimed_selectors.setdefault(selector, key) == key,
                "interleavings and replay require independent native selectors",
            )


def validate_interleavings(
    raw: Declaration,
    boundaries: dict[str, str],
    clauses: dict[str, Declaration],
    proofs: dict[str, Declaration],
) -> None:
    """Require one deterministic interleaving per async role and an idempotent replay proof."""
    claimed: dict[tuple[str, str, str], str] = {}
    require(
        isinstance(raw["interleavings"], list) and raw["interleavings"],
        "missing deterministic interleavings",
    )
    covered_roles: set[str] = set()
    race_ids: set[str] = set()
    race_clauses: set[str] = set()
    for race in raw["interleavings"]:
        mapping(race, ("id", "pause", "mutate", "resume", "persistence", "clause"))
        key = ident(race["id"])
        require(key not in race_ids, "duplicate interleaving")
        race_ids.add(key)
        pause, resume = ident(race["pause"]), ident(race["resume"])
        require(
            pause in boundaries and resume in boundaries and pause != resume,
            "invalid interleaving endpoints",
        )
        prose(race["mutate"])
        prose(race["persistence"])
        clause_id = race["clause"]
        require(
            ident(clause_id) not in race_clauses,
            "interleavings must bind independent assertion clauses",
        )
        race_clauses.add(clause_id)
        _race_clause(
            clause_id, (pause, resume), INTERLEAVING_KINDS, boundaries, clauses, proofs, claimed
        )
        covered_roles.update((pause, resume))
    require(
        set(boundaries) <= covered_roles,
        "missing deterministic interleaving coverage for async roles",
    )
    recovery = mapping(raw["recovery"], ("idempotency", "replay_clause"))
    prose(recovery["idempotency"])
    _race_clause(
        recovery["replay_clause"], ("dispatch",), REPLAY_KINDS, boundaries, clauses, proofs, claimed
    )


def concurrency_definition(
    raw: object,
    contract: Declaration,
    clauses: dict[str, Declaration],
    proofs: dict[str, Declaration],
) -> Declaration:
    """Validate protected lifecycle, witness and native race/replay proof bindings."""
    concurrency = mapping(
        raw,
        (
            "lifecycle",
            "witness",
            "roles",
            "actual_use",
            "publication",
            "resolver",
            "interleavings",
            "recovery",
        ),
    )
    boundaries = async_boundaries(concurrency["roles"], contract)
    validate_lifecycle(concurrency["lifecycle"], boundaries)
    validate_witness(concurrency["witness"])
    validate_actual_use(concurrency, boundaries)
    validate_interleavings(concurrency, boundaries, clauses, proofs)
    return concurrency
