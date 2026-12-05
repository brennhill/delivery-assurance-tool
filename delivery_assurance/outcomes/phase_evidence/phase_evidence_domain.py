"""Evaluate attested observations of outcome clauses for one decision phase.

Projects implement attestations against their trusted runner and receipt store; the controller
never trusts a candidate-provided receipt just because its shape is valid.
"""

from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from typing import Protocol

from delivery_assurance.outcomes.contract.contract_domain import (
    Admission,
    binding,
    control_binding,
)
from delivery_assurance.outcomes.outcome_declaration.outcome_declaration_domain import require
from delivery_assurance.outcomes.outcome_graph.outcome_graph_domain import (
    CompiledLeaf,
    compile_outcomes,
)

PHASE_STATUSES = ("pass", "fail", "incomplete")
OBSERVED_OUTCOMES = ("pass", "fail")


@dataclass(frozen=True)
class ObservedAssertion:
    """Result supplied by a protected adapter, not parsed from candidate files."""

    proof: str
    assertion: str
    definition: str
    candidate: str
    environment: str
    phase: str
    assertion_definition: str
    execution: str
    outcome: str
    boundaries: tuple[str, ...]
    evidence: str
    capabilities: tuple[str, ...] = ()


@dataclass(frozen=True)
class ClauseReport:
    operation: str
    clause: str
    status: str
    contradictions: tuple[str, ...]
    incomplete: tuple[str, ...]
    evidence: tuple[str, ...]


@dataclass(frozen=True)
class PhaseScope:
    candidate: str
    environment: str
    decision: str


@dataclass(frozen=True)
class ApprovedInput:
    """Immutable execution inputs independently resolved by the controller."""

    issuer: str
    adapter_digest: str
    input_digest: str
    candidate_components: dict[str, str]


class TrustedEvidence(Protocol):
    def observe(self, leaf: CompiledLeaf, scope: PhaseScope) -> Sequence[ObservedAssertion]:
        """Return independently attested observations, including proof/input integrity."""
        ...


@dataclass(frozen=True)
class DecisionResult:
    scope: PhaseScope
    compiled: tuple[CompiledLeaf, ...]
    status: str
    reports: tuple[ClauseReport, ...]


def combined_status(statuses: Iterable[str]) -> str:
    """Combine statuses: a contradiction outranks missing evidence, which outranks a pass."""
    seen = set(statuses)
    return "fail" if "fail" in seen else "incomplete" if "incomplete" in seen else "pass"


@dataclass
class _ClauseCheck:
    """Accumulate one clause's verified observations, contradictions and missing evidence."""

    admission: Admission
    phase: str
    candidate: str
    environment: str
    indexed: dict[tuple[str, str], list[ObservedAssertion]]
    incomplete: list[str] = field(default_factory=list)
    contradictions: list[str] = field(default_factory=list)
    evidence: list[str] = field(default_factory=list)

    def _matches(self, row: ObservedAssertion, proof: str) -> bool:
        expected = self.admission.proofs[proof]
        return (
            row.definition == self.admission.definition_digests[proof]
            and row.candidate == self.candidate
            and row.environment == self.environment
            and row.phase == self.phase
            and row.execution == "completed"
            and set(row.boundaries) == set(expected["observes"])
            and set(row.capabilities) == set(expected.get("requires", ()))
            and bool(row.assertion_definition)
            and bool(row.evidence)
            and row.outcome in OBSERVED_OUTCOMES
        )

    def verified(self, proof: str, assertion: str) -> ObservedAssertion | None:
        rows = self.indexed.get((proof, assertion), [])
        label = f"{proof}/{assertion}"
        if len(rows) != 1:
            self.incomplete.append(f"{label}: missing/duplicate observation")
            return None
        row = rows[0]
        if not self._matches(row, proof):
            self.incomplete.append(f"{label}: incomplete/mismatched observation")
            return None
        self.evidence.append(row.evidence)
        return row

    def positives(
        self, bindings: Iterable[tuple[str, str]]
    ) -> dict[tuple[str, str], ObservedAssertion]:
        """Record a rejected positive as a contradiction; return the verified positives."""
        valid = {}
        for proof, assertion in bindings:
            row = self.verified(proof, assertion)
            if row is not None:
                valid[proof, assertion] = row
                if row.outcome == "fail":
                    self.contradictions.append(f"{proof}/{assertion}: positive rejected")
        return valid

    def controls(
        self,
        bindings: Iterable[tuple[str, str, str]],
        valid: dict[tuple[str, str], ObservedAssertion],
    ) -> None:
        """Record an accepted counterexample of the same assertion as a contradiction."""
        for proof, assertion, against in bindings:
            row = self.verified(proof, assertion)
            paired = valid.get((against, assertion))
            if row is None:
                continue
            if paired is None or row.assertion_definition != paired.assertion_definition:
                self.incomplete.append(f"{proof}/{assertion}: unmatched assertion definition")
            elif row.outcome == "pass":
                self.contradictions.append(f"{proof}/{assertion}: accepted counterexample")


def evaluate_clause(  # noqa: PLR0913, PLR0917 — the documented controller interface.
    admission: Admission,
    operation: str,
    clause_id: str,
    phase: str,
    candidate: str,
    environment: str,
    observations: Iterable[ObservedAssertion],
) -> ClauseReport:
    """Evaluate attested observations; authentication belongs to the protected caller.

    Missing/stale observations are not contradiction. Preserve verified contradictions
    independently of incomplete sibling evidence. Negative controls must observe the
    same assertion implementation as their exact positive pair.
    """
    contract = admission.operations[operation]
    clause = next(c for c in contract["clauses"] if c["id"] == clause_id)
    positives = [binding(item) for item in clause["proofs"][phase]]
    controls = [
        control_binding(item)
        for item in clause["negative"]
        if admission.proofs[item["proof"]]["decision"] == phase
    ]
    indexed: dict[tuple[str, str], list[ObservedAssertion]] = {}
    for observed in observations:
        indexed.setdefault((observed.proof, observed.assertion), []).append(observed)
    check = _ClauseCheck(admission, phase, candidate, environment, indexed)
    if admission.missing_selectors:
        check.incomplete.append("unresolved native definitions")
    valid = check.positives(positives)
    check.controls(controls, valid)
    status = "fail" if check.contradictions else "incomplete" if check.incomplete else "pass"
    return ClauseReport(
        operation,
        clause_id,
        status,
        tuple(check.contradictions),
        tuple(check.incomplete),
        tuple(sorted(set(check.evidence))),
    )


def evaluate_leaf(
    admission: Admission, leaf: CompiledLeaf, scope: PhaseScope, trusted: TrustedEvidence
) -> ClauseReport:
    """Evaluate one compiled leaf in ``scope`` from the trusted adapter's observations."""
    return evaluate_clause(
        admission,
        leaf.operation,
        leaf.clause,
        scope.decision,
        scope.candidate,
        scope.environment,
        trusted.observe(leaf, scope),
    )


def verify_phase(
    admission: Admission, scope: PhaseScope, trusted: TrustedEvidence
) -> DecisionResult:
    """Verify all enrolled operation clauses for one phase using a protected adapter."""
    leaves = compile_outcomes(admission, scope.decision)
    reports = tuple(evaluate_leaf(admission, leaf, scope, trusted) for leaf in leaves)
    status = combined_status(row.status for row in reports)
    return DecisionResult(scope, leaves, status, reports)


def _phase_status(result: DecisionResult) -> str:
    expected = {(leaf.operation, leaf.clause) for leaf in result.compiled}
    actual = {(report.operation, report.clause) for report in result.reports}
    require(
        expected == actual and len(result.reports) == len(expected),
        "missing/duplicate clause report",
    )
    require(
        all(row.status in PHASE_STATUSES for row in result.reports), "unknown clause report status"
    )
    status = combined_status(row.status for row in result.reports)
    require(status == result.status, "inconsistent phase result")
    return status


def complete(
    admission: Admission,
    candidate: str,
    environments: Mapping[str, str],
    decisions: Sequence[DecisionResult],
) -> str:
    """Aggregate exact integrated candidate results, never reclassifying stale evidence."""
    require(admission.full_inventory, "full approved inventory required for completion")
    require(set(environments) == set(admission.phases), "missing/unknown completion phase")
    require(len(decisions) == len(admission.phases), "missing/duplicate completion result")
    by_phase = {result.scope.decision: result for result in decisions}
    require(set(by_phase) == set(admission.phases), "missing/duplicate phase")
    statuses = []
    for phase, environment in environments.items():
        result = by_phase[phase]
        if (
            result.scope.candidate != candidate
            or result.scope.environment != environment
            or result.compiled != compile_outcomes(admission, phase)
        ):
            statuses.append("incomplete")
        else:
            statuses.append(_phase_status(result))
    return combined_status(statuses)
