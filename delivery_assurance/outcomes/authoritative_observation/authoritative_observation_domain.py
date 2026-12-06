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
    require,
    versioned,
)
from delivery_assurance.platform.documents import FINGERPRINT, GateError, matches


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
        ),
    )
    for key in ("predicate", "adapter", "case", "intervention"):
        ident(row[key])
    for key in ("predicate_digest", "adapter_digest"):
        require(matches(FINGERPRINT, row[key]), f"invalid semantic {key}")
    require(type(row["readback"]) is bool, "readback applicability must be approved")
    return row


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


ObservationReader = Callable[[Mapping[str, str]], DurableObservation]
Predicate = Callable[[DurableObservation], bool]


@dataclass(frozen=True)
class ObservationAuthority:
    """One independently approved version of an actual observation adapter and oracle."""

    adapter: str
    adapter_digest: str
    predicate: str
    predicate_digest: str
    read: ObservationReader
    evaluate: Predicate
    verify_control: Callable[[DurableObservation, DurableObservation], bool]

    def verify(
        self, definition: Declaration, expected: ExecutionIdentity, artifacts: Mapping[str, str]
    ) -> SemanticResult:
        """Re-observe authoritative evidence and evaluate the exact registered predicate."""
        require(
            definition["adapter"] == self.adapter
            and definition["adapter_digest"] == self.adapter_digest
            and definition["predicate"] == self.predicate
            and definition["predicate_digest"] == self.predicate_digest,
            "unapproved observation adapter or predicate",
        )
        require(
            expected.case == definition["case"]
            and expected.intervention == definition["intervention"],
            "unapproved case or intervention",
        )
        require(bool(artifacts), "missing authoritative observation artifacts")
        require(
            all(
                (
                    expected.run_id,
                    expected.deployment,
                    expected.operation,
                    expected.entity,
                    expected.correlation,
                    expected.candidate_components,
                )
            ),
            "incomplete execution identity",
        )
        require(
            matches(FINGERPRINT, expected.deployment)
            and matches(FINGERPRINT, expected.input_digest),
            "deployment and actual inputs require immutable content digests",
        )
        try:
            observation = self.read(artifacts)
        except Exception as error:  # Application-owned reader must fail closed.
            raise GateError("authoritative reader did not complete") from error
        require(observation.identity == expected, "actual observation scope mismatch")
        require(observation.completed is True, "actual execution incomplete")
        require(
            not definition["readback"] or observation.persisted is True,
            "persisted readback incomplete",
        )
        try:
            satisfied = self.evaluate(observation)
        except Exception as error:  # Application-owned predicate must fail closed.
            raise GateError("authoritative predicate did not complete") from error
        require(type(satisfied) is bool, "predicate has no exact boolean result")
        return SemanticResult(
            observation.identity,
            self.predicate,
            self.predicate_digest,
            self.adapter,
            self.adapter_digest,
            satisfied,
            observation,
            self.verify_control,
        )
