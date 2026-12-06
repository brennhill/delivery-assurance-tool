"""Evaluate attested observations of outcome clauses for one decision phase.

Projects implement attestations against their trusted runner and receipt store; the controller
never trusts a candidate-provided receipt just because its shape is valid.
"""

from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from typing import Protocol

from delivery_assurance.outcomes.authoritative_observation.authoritative_observation_domain import (
    ExecutionIdentity,
    SemanticResult,
)
from delivery_assurance.outcomes.contract.contract_domain import (
    Admission,
    ExtensionValidator,
    binding,
    control_binding,
    revalidate_inventory_extensions,
)
from delivery_assurance.outcomes.outcome_declaration.outcome_declaration_domain import require
from delivery_assurance.outcomes.outcome_graph.outcome_graph_domain import (
    CompiledLeaf,
    compile_outcomes,
)
from delivery_assurance.platform.documents import FINGERPRINT, GateError, matches

PHASE_STATUSES = ("pass", "fail", "incomplete")
OBSERVED_OUTCOMES = ("pass", "fail")


@dataclass(frozen=True)
class ReceiptReference:
    receipt_id: str
    receipt_digest: str
    run_id: str
    artifacts: Mapping[str, str]
    inventory_extensions: Mapping[str, str] = field(default_factory=dict)


@dataclass(frozen=True)
class ObservationIssue:
    proof: str
    reason: str
    receipt: str | None = None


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
    semantic: SemanticResult | None = None
    receipt: ReceiptReference | None = None


@dataclass(frozen=True)
class PredicateReport:
    proof: str
    predicate: str
    predicate_digest: str
    adapter: str
    adapter_digest: str
    entrypoints: Mapping[str, str]
    identity: ExecutionIdentity
    satisfied: bool
    observed_at: str
    evidence: str
    explanation: str
    receipt: ReceiptReference


@dataclass(frozen=True)
class ControlReport:
    proof: str
    against: str
    permitted_changes: tuple[str, ...]
    actual_changes: tuple[str, ...]
    matched: bool
    reason: str


@dataclass(frozen=True)
class ClauseReport:
    operation: str
    clause: str
    status: str
    contradictions: tuple[str, ...]
    incomplete: tuple[str, ...]
    evidence: tuple[str, ...]
    predicates: tuple[PredicateReport, ...] = ()
    controls: tuple[ControlReport, ...] = ()
    issues: tuple[ObservationIssue, ...] = ()

    @property
    def verdict(self) -> str:
        return {"pass": "proven", "fail": "contradicted", "incomplete": "unproven"}[self.status]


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
    execution: ExecutionIdentity | None = None


class TrustedEvidence(Protocol):
    def observe(
        self, leaf: CompiledLeaf, scope: PhaseScope
    ) -> Sequence[ObservedAssertion | ObservationIssue]:
        """Return independently attested observations, including proof/input integrity."""
        ...


@dataclass(frozen=True)
class DecisionResult:
    scope: PhaseScope
    compiled: tuple[CompiledLeaf, ...]
    status: str
    reports: tuple[ClauseReport, ...]

    @property
    def verdict(self) -> str:
        return {"pass": "proven", "fail": "contradicted", "incomplete": "unproven"}[self.status]


def combined_status(statuses: Iterable[str]) -> str:
    """Combine statuses: a contradiction outranks missing evidence, which outranks a pass."""
    seen = set(statuses)
    return "fail" if "fail" in seen else "pass" if seen == {"pass"} else "incomplete"


@dataclass
class _ClauseCheck:
    """Accumulate one clause's verified observations, contradictions and missing evidence."""

    admission: Admission
    phase: str
    operation: str
    candidate: str
    environment: str
    indexed: dict[tuple[str, str], list[ObservedAssertion]]
    incomplete: list[str] = field(default_factory=list)
    contradictions: list[str] = field(default_factory=list)
    evidence: list[str] = field(default_factory=list)
    predicates: list[PredicateReport] = field(default_factory=list)
    control_reports: list[ControlReport] = field(default_factory=list)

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
        semantic = row.semantic
        definition = self.admission.proofs[proof].get("semantic")
        if (
            semantic is None
            or definition is None
            or not self._semantic_matches(semantic, definition)
        ):
            self.incomplete.append(f"{label}: no verified authoritative predicate")
            return None
        if (
            row.receipt is None
            or row.receipt.run_id != semantic.identity.run_id
            or not row.receipt.artifacts
            or row.receipt.inventory_extensions != self.admission.extension_digests
            or not matches(FINGERPRINT, row.receipt.receipt_digest)
            or not all(matches(FINGERPRINT, value) for value in row.receipt.artifacts.values())
        ):
            self.incomplete.append(f"{label}: missing authoritative receipt manifest")
            return None
        if set(semantic.identity.boundaries) != set(row.boundaries):
            self.incomplete.append(f"{label}: authoritative boundary mismatch")
            return None
        if semantic.identity.coverage != "enumerated":
            self.incomplete.append(
                f"{label}: sampled evidence does not establish complete case coverage"
            )
        self.evidence.append(row.evidence)
        self.predicates.append(
            PredicateReport(
                proof,
                semantic.predicate,
                semantic.predicate_digest,
                semantic.adapter,
                semantic.adapter_digest,
                {
                    key: definition[key]
                    for key in (
                        "adapter_entrypoint",
                        "predicate_entrypoint",
                        "case_entrypoint",
                        "control_entrypoint",
                    )
                },
                semantic.identity,
                semantic.satisfied,
                semantic.observation.observed_at.isoformat(),
                row.evidence,
                semantic.explanation,
                row.receipt,
            )
        )
        return row

    def _semantic_matches(self, result: SemanticResult, definition: Mapping[str, object]) -> bool:
        identity = result.identity
        return (
            identity.candidate == self.candidate
            and identity.environment == self.environment
            and identity.phase == self.phase
            and identity.operation == self.operation
            and identity.case == definition["case"]
            and identity.intervention == definition["intervention"]
            and identity.case_definition_digest == definition["case_definition_digest"]
            and identity.coverage == definition["coverage"]
            and result.predicate == definition["predicate"]
            and result.predicate_digest == definition["predicate_digest"]
            and result.adapter == definition["adapter"]
            and result.adapter_digest == definition["adapter_digest"]
            and result.observation.identity == identity
            and result.observation.completed is True
            and (not definition["readback"] or result.observation.persisted is True)
            and type(result.satisfied) is bool
        )

    def positives(
        self, bindings: Iterable[tuple[str, str]]
    ) -> dict[tuple[str, str], ObservedAssertion]:
        """Record a rejected positive as a contradiction; return the verified positives."""
        valid = {}
        for proof, assertion in bindings:
            row = self.verified(proof, assertion)
            if row is not None:
                valid[proof, assertion] = row
                if row.semantic is None:
                    continue
                if not row.semantic.satisfied:
                    self.contradictions.append(
                        f"{proof}/{assertion}: positive predicate contradicted"
                    )
                elif row.outcome != "pass":
                    self.incomplete.append(f"{proof}/{assertion}: native test did not pass")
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
            else:
                self._check_intervention(row, paired, proof, assertion)

    def _check_intervention(
        self, row: ObservedAssertion, paired: ObservedAssertion, proof: str, assertion: str
    ) -> None:
        if row.semantic is None or paired.semantic is None:
            self.incomplete.append(f"{proof}/{assertion}: missing control predicate")
            return
        negative, positive = row.semantic, paired.semantic
        allowed = tuple(self.admission.proofs[proof]["semantic"]["control_changes"])
        a, b = positive.identity, negative.identity
        changes = tuple(
            field
            for field in ("candidate_components", "deployment", "entity", "input_digest")
            if getattr(a, field) != getattr(b, field)
        )
        common = (
            a.candidate == b.candidate
            and a.environment == b.environment
            and a.phase == b.phase
            and a.operation == b.operation
            and a.case == b.case
            and a.case_definition_digest == b.case_definition_digest
            and a.boundaries == b.boundaries
            and a.run_id != b.run_id
            and set(changes) <= set(allowed)
        )
        try:
            matched = (
                common
                and positive.verify_control(positive.observation, negative.observation) is True
            )
            reason = (
                "target intervention matched"
                if matched
                else "unmatched observed target intervention"
            )
        except Exception:  # noqa: BLE001 — application-owned callback failure means incomplete.
            matched = False
            reason = "target control verifier did not complete"
        self.control_reports.append(
            ControlReport(proof, paired.proof, allowed, changes, matched, reason)
        )
        if not matched:
            self.incomplete.append(f"{proof}/{assertion}: {reason}")
        elif negative.satisfied:
            self.contradictions.append(f"{proof}/{assertion}: target counterexample accepted")
        elif row.outcome != "fail":
            self.incomplete.append(f"{proof}/{assertion}: native assertion did not reject control")


def evaluate_clause(  # noqa: PLR0913, PLR0917 — the documented controller interface.
    admission: Admission,
    operation: str,
    clause_id: str,
    phase: str,
    candidate: str,
    environment: str,
    observations: Iterable[object],
    *,
    extension_validators: Mapping[str, ExtensionValidator] | None = None,
) -> ClauseReport:
    """Evaluate attested observations; authentication belongs to the protected caller.

    Missing/stale observations are not contradiction. Preserve verified contradictions
    independently of incomplete sibling evidence. Negative controls must observe the
    same assertion implementation as their exact positive pair.
    """
    try:
        revalidate_inventory_extensions(admission, extension_validators)
    except GateError:
        return ClauseReport(
            operation,
            clause_id,
            "incomplete",
            (),
            ("current protected extension validation failed",),
            (),
        )
    contract = admission.operations[operation]
    clause = next(c for c in contract["clauses"] if c["id"] == clause_id)
    positives = [binding(item) for item in clause["proofs"][phase]]
    controls = [
        control_binding(item)
        for item in clause["negative"]
        if admission.proofs[item["proof"]]["decision"] == phase
    ]
    indexed: dict[tuple[str, str], list[ObservedAssertion]] = {}
    issues = []
    for observed in observations:
        if isinstance(observed, ObservationIssue):
            issues.append(observed)
        elif isinstance(observed, ObservedAssertion):
            indexed.setdefault((observed.proof, observed.assertion), []).append(observed)
        else:
            issues.append(ObservationIssue(operation, "invalid typed observation result"))
    check = _ClauseCheck(admission, phase, operation, candidate, environment, indexed)
    check.incomplete.extend(f"{issue.proof}: {issue.reason}" for issue in issues)
    if admission.missing_selectors:
        check.incomplete.append("unresolved native definitions")
    if (
        not admission.semantic_coverage
        or not matches(FINGERPRINT, admission.requirements_digest)
        or "domain" not in clause
    ):
        check.incomplete.append("complete approved predicate domain not established")
    else:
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
        tuple(check.predicates),
        tuple(check.control_reports),
        tuple(issues),
    )


def evaluate_leaf(
    admission: Admission,
    leaf: CompiledLeaf,
    scope: PhaseScope,
    trusted: TrustedEvidence,
    *,
    extension_validators: Mapping[str, ExtensionValidator] | None = None,
) -> ClauseReport:
    """Evaluate one compiled leaf in ``scope`` from the trusted adapter's observations."""
    try:
        revalidate_inventory_extensions(admission, extension_validators)
        require(leaf in compile_outcomes(admission, scope.decision), "unknown/stale compiled leaf")
    except GateError:
        return ClauseReport(
            leaf.operation,
            leaf.clause,
            "incomplete",
            (),
            ("current protected admission or leaf validation failed",),
            (),
        )
    try:
        observations = trusted.observe(leaf, scope)
    except Exception:  # noqa: BLE001 — an incomplete external adapter cannot establish truth.
        observations = (ObservationIssue(leaf.id, "trusted observation adapter did not complete"),)
    return evaluate_clause(
        admission,
        leaf.operation,
        leaf.clause,
        scope.decision,
        scope.candidate,
        scope.environment,
        observations,
        extension_validators=extension_validators,
    )


def verify_phase(
    admission: Admission,
    scope: PhaseScope,
    trusted: TrustedEvidence,
    *,
    extension_validators: Mapping[str, ExtensionValidator] | None = None,
) -> DecisionResult:
    """Verify all enrolled operation clauses for one phase using a protected adapter."""
    try:
        leaves = compile_outcomes(admission, scope.decision)
    except GateError:
        return DecisionResult(scope, (), "incomplete", ())
    reports = tuple(
        evaluate_leaf(admission, leaf, scope, trusted, extension_validators=extension_validators)
        for leaf in leaves
    )
    status = combined_status(row.status for row in reports)
    if not admission.full_inventory and status == "pass":
        status = "incomplete"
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


def complete(  # noqa: PLR0913 — exact protected phase and extension inputs.
    admission: Admission,
    candidate: str,
    environments: Mapping[str, str],
    decisions: Sequence[DecisionResult],
    *,
    trusted: Mapping[str, TrustedEvidence] | None = None,
    extension_validators: Mapping[str, ExtensionValidator] | None = None,
) -> str:
    """Aggregate exact integrated candidate results, never reclassifying stale evidence."""
    require(admission.full_inventory, "full approved inventory required for completion")
    try:
        revalidate_inventory_extensions(admission, extension_validators)
    except GateError:
        return "incomplete"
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
            _phase_status(result)
            if trusted is None or phase not in trusted:
                statuses.append("incomplete")
            else:
                refreshed = verify_phase(
                    admission,
                    result.scope,
                    trusted[phase],
                    extension_validators=extension_validators,
                )
                statuses.append(refreshed.status)
    return combined_status(statuses)
