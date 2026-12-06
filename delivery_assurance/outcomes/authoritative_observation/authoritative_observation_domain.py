"""Protected executable predicates and authoritative, independently acquired observations.

The project controller owns the actual observation adapter and oracle. These
records bind their results to an approved execution and a finite domain case;
a native pytest report cannot supply this authority.
"""

from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import datetime

from delivery_assurance.outcomes.outcome_declaration.outcome_declaration_domain import (
    Declaration,
    ident,
    prose,
    require,
    versioned,
)
from delivery_assurance.platform.documents import FINGERPRINT, matches


def semantic_definition(raw: object) -> Declaration:
    """Identify protected executable code, not an assertion language."""
    row = versioned(
        raw,
        (
            "predicate",
            "predicate_digest",
            "adapter",
            "adapter_digest",
            "case",
            "intervention",
            "readback",
            "case_definition_digest",
            "coverage",
            "control_changes",
            "predicate_entrypoint",
            "adapter_entrypoint",
            "control_entrypoint",
            "case_entrypoint",
        ),
    )
    for key in ("predicate", "adapter", "case", "intervention"):
        ident(row[key])
    for key in ("predicate_digest", "adapter_digest", "case_definition_digest"):
        require(matches(FINGERPRINT, row[key]), f"invalid semantic {key}")
    for key in (
        "predicate_entrypoint",
        "adapter_entrypoint",
        "control_entrypoint",
        "case_entrypoint",
    ):
        prose(row[key])
    require(type(row["readback"]) is bool, "readback applicability must be approved")
    require(row["coverage"] in {"enumerated", "sampled"}, "unknown case coverage")
    changes = row["control_changes"]
    require(
        isinstance(changes, list) and all(isinstance(change, str) for change in changes),
        "invalid approved control scope changes",
    )
    require(
        set(changes) <= {"input_digest", "deployment", "candidate_components", "entity"}
        and len(set(changes)) == len(changes),
        "unknown or duplicate approved control scope change",
    )
    return {**row, "control_changes": sorted(changes)}


@dataclass(frozen=True)
class ExecutionIdentity:
    """Actual deployment and operation identity, independently resolved by the controller."""

    run_id: str
    candidate: str
    candidate_components: Mapping[str, str]
    environment: str
    phase: str
    input_digest: str
    deployment: str
    operation: str
    entity: str
    correlation: str
    case: str
    intervention: str
    case_definition_digest: str
    coverage: str
    boundaries: tuple[str, ...]


@dataclass(frozen=True)
class DurableObservation:
    """An adapter-observed actual execution and independently read persisted state.

    The adapter must obtain the readback from the authoritative persistence boundary.
    It must independently identify the actual execution, not copy the requested identity.
    """

    identity: ExecutionIdentity
    observed_at: datetime
    completed: bool
    persisted: bool
    before: Mapping[str, object]
    after: Mapping[str, object]
    facts: Mapping[str, object]


@dataclass(frozen=True)
class SemanticResult:
    """Narrow result of running a protected atomic predicate on an actual observation."""

    identity: ExecutionIdentity
    predicate: str
    predicate_digest: str
    adapter: str
    adapter_digest: str
    satisfied: bool
    observation: DurableObservation
    verify_control: Callable[[DurableObservation, DurableObservation], bool]
    explanation: str = ""


ObservationReader = Callable[[Mapping[str, str]], object]


@dataclass(frozen=True)
class PredicateEvaluation:
    """Optional explanation chosen by the oracle; never replaces its boolean."""

    satisfied: bool
    explanation: str = ""


Predicate = Callable[[DurableObservation], bool | PredicateEvaluation]
