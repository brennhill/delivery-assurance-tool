"""Measure approved code closure and interpret independently acquired observations."""

import inspect
import re
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

from delivery_assurance.outcomes.authoritative_observation.authoritative_observation_domain import (
    DurableObservation,
    ExecutionIdentity,
    ObservationReader,
    Predicate,
    PredicateEvaluation,
    SemanticResult,
)
from delivery_assurance.outcomes.outcome_declaration.outcome_declaration_domain import (
    Declaration,
    require,
)
from delivery_assurance.platform.digests import input_digest
from delivery_assurance.platform.documents import FINGERPRINT, GateError, matches


def executable_entrypoint(callback: Callable[..., object]) -> str:
    """Name the exact ordinary executable callback in its measured bundle."""
    module = getattr(callback, "__module__", "")
    symbol = getattr(callback, "__qualname__", "")
    require(bool(module and symbol), "callback has no stable executable entrypoint")
    return f"{module}:{symbol}"


@dataclass(frozen=True)
class ApprovedCode:
    """Protected actual code/dependency closure selected by the controller.

    The controller must load callbacks from this immutable bundle; hashing a
    file is not a runtime isolation or provenance mechanism by itself.
    """

    root: Path
    inputs: tuple[str, ...]

    def verify(self, expected: str, *callbacks: Callable[..., object]) -> None:
        require(bool(self.inputs), "empty approved executable closure")
        require(
            input_digest(self.root, self.inputs) == expected, "approved executable code changed"
        )
        for callback in callbacks:
            try:
                source = inspect.getsourcefile(callback)
            except TypeError as error:
                raise GateError("approved callback has no measurable source wrapper") from error
            require(source is not None, "approved callback has no measurable source wrapper")
            if source is None:
                raise GateError("approved callback has no measurable source wrapper")
            actual = Path(source).resolve()
            require(
                any(
                    actual == (self.root / item).resolve()
                    or (
                        (self.root / item).is_dir()
                        and actual.is_relative_to((self.root / item).resolve())
                    )
                    for item in self.inputs
                ),
                "loaded callback outside approved code closure",
            )


def _validate_execution_identity(identity: object) -> ExecutionIdentity:
    """Reject malformed dynamically decoded identities before interpreting facts."""
    if not isinstance(identity, ExecutionIdentity):
        raise GateError("invalid observation identity")
    text_fields: tuple[object, ...] = (
        identity.run_id,
        identity.candidate,
        identity.environment,
        identity.phase,
        identity.operation,
        identity.entity,
        identity.correlation,
        identity.case,
        identity.intervention,
    )
    for value in text_fields:
        require(isinstance(value, str) and bool(value.strip()), "incomplete execution identity")
    components: object = identity.candidate_components
    require(
        isinstance(components, Mapping)
        and bool(components)
        and all(
            isinstance(name, str)
            and name
            and isinstance(value, str)
            and (
                matches(FINGERPRINT, value)
                or re.fullmatch(r"git:(?:[0-9a-f]{40}|[0-9a-f]{64})", value)
            )
            for name, value in components.items()
        ),
        "invalid immutable component identity",
    )
    boundaries: object = identity.boundaries
    require(
        isinstance(boundaries, tuple)
        and bool(boundaries)
        and all(isinstance(value, str) and value for value in boundaries)
        and len(set(boundaries)) == len(boundaries),
        "invalid authoritative boundaries",
    )
    require(
        matches(FINGERPRINT, identity.deployment) and matches(FINGERPRINT, identity.input_digest),
        "deployment and actual inputs require immutable content digests",
    )
    return identity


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
    adapter_code: ApprovedCode
    predicate_code: ApprovedCode
    case_definitions: Mapping[str, ApprovedCode]
    verify_case: Callable[[DurableObservation, str], bool]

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
            and expected.intervention == definition["intervention"]
            and expected.case_definition_digest == definition["case_definition_digest"]
            and expected.coverage == definition["coverage"],
            "unapproved case or intervention",
        )
        require(bool(artifacts), "missing authoritative observation artifacts")
        _validate_execution_identity(expected)
        require(
            all(
                definition[key] == executable_entrypoint(callback)
                for key, callback in (
                    ("adapter_entrypoint", self.read),
                    ("predicate_entrypoint", self.evaluate),
                    ("case_entrypoint", self.verify_case),
                    ("control_entrypoint", self.verify_control),
                )
            ),
            "loaded executable entrypoint differs from approved definition",
        )
        self.adapter_code.verify(self.adapter_digest, self.read)
        self.predicate_code.verify(
            self.predicate_digest, self.evaluate, self.verify_case, self.verify_control
        )
        case_code = self.case_definitions.get(expected.case)
        require(case_code is not None, "unsupported approved case definition")
        if case_code is None:
            raise GateError("unsupported approved case definition")
        case_code.verify(expected.case_definition_digest)
        try:
            observation = self.read(artifacts)
        except Exception as error:  # Application-owned reader must fail closed.
            raise GateError("authoritative reader did not complete") from error
        if not isinstance(observation, DurableObservation):
            raise GateError("invalid authoritative observation type")
        require(
            _validate_execution_identity(observation.identity) == expected,
            "actual observation scope mismatch",
        )
        observed_at: object = observation.observed_at
        facts: tuple[object, ...] = (observation.before, observation.after, observation.facts)
        require(
            isinstance(observed_at, datetime)
            and all(isinstance(value, Mapping) for value in facts),
            "invalid authoritative observation shape",
        )
        require(type(observation.persisted) is bool, "invalid readback status")
        require(observation.completed is True, "actual execution incomplete")
        require(
            not definition["readback"] or observation.persisted is True,
            "persisted readback incomplete",
        )
        try:
            member = self.verify_case(observation, expected.case_definition_digest)
            require(member is True, "actual case membership or observation completeness unverified")
            evaluated = self.evaluate(observation)
        except GateError:
            raise
        except Exception as error:  # Application-owned predicate must fail closed.
            raise GateError("authoritative predicate did not complete") from error
        explanation = evaluated.explanation if isinstance(evaluated, PredicateEvaluation) else ""
        satisfied = evaluated.satisfied if isinstance(evaluated, PredicateEvaluation) else evaluated
        require(type(satisfied) is bool, "predicate has no exact boolean result")
        require(isinstance(explanation, str), "invalid predicate explanation")
        self.adapter_code.verify(self.adapter_digest, self.read)
        self.predicate_code.verify(
            self.predicate_digest, self.evaluate, self.verify_case, self.verify_control
        )
        case_code.verify(expected.case_definition_digest)
        return SemanticResult(
            observation.identity,
            self.predicate,
            self.predicate_digest,
            self.adapter,
            self.adapter_digest,
            satisfied,
            observation,
            self._verified_control,
            explanation,
        )

    def _verified_control(self, positive: DurableObservation, negative: DurableObservation) -> bool:
        self.predicate_code.verify(
            self.predicate_digest, self.evaluate, self.verify_case, self.verify_control
        )
        result = self.verify_control(positive, negative)
        self.predicate_code.verify(
            self.predicate_digest, self.evaluate, self.verify_case, self.verify_control
        )
        return result
