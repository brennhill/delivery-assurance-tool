"""Protected controller boundary for an Outcome Contracts decision.

Projects implement attestations against their trusted runner and receipt store; the
controller never trusts a candidate-provided receipt just because its shape is valid.
"""
from dataclasses import dataclass
import json
from pathlib import Path
from typing import Protocol

from delivery_assurance_outcomes import Admission, CompiledLeaf, ObservedAssertion, compile_outcomes, evaluate_clause, digest, require


@dataclass(frozen=True)
class PhaseScope:
    candidate: str
    environment: str
    decision: str


class TrustedEvidence(Protocol):
    def observe(self, leaf: CompiledLeaf, scope: PhaseScope) -> tuple[ObservedAssertion, ...]:
        """Return independently attested observations, including proof/input integrity."""
        ...


@dataclass(frozen=True)
class DecisionResult:
    scope: PhaseScope
    compiled: tuple[CompiledLeaf, ...]
    status: str
    reports: tuple


def verify_phase(admission: Admission, scope: PhaseScope, trusted: TrustedEvidence):
    """Verify all enrolled operation clauses for one phase using a protected adapter."""
    leaves = compile_outcomes(admission, scope.decision)
    reports = tuple(evaluate_clause(admission, leaf.operation, leaf.clause, scope.decision,
                                    scope.candidate, scope.environment, trusted.observe(leaf, scope)) for leaf in leaves)
    status = 'fail' if any(row.status == 'fail' for row in reports) else 'incomplete' if any(row.status == 'incomplete' for row in reports) else 'pass'
    return DecisionResult(scope, leaves, status, reports)


def complete(admission: Admission, candidate: str, environments, decisions):
    """Aggregate exact integrated candidate results, never reclassifying stale evidence."""
    require(set(environments) == set(admission.phases), 'missing/unknown completion phase')
    require(len(decisions) == len(admission.phases), 'missing/duplicate completion result')
    by_phase = {result.scope.decision: result for result in decisions}
    require(set(by_phase) == set(admission.phases), 'missing/duplicate phase')
    statuses = []
    for phase, environment in environments.items():
        result = by_phase[phase]
        if result.scope.candidate != candidate or result.scope.environment != environment or result.compiled != compile_outcomes(admission, phase):
            statuses.append('incomplete')
        else:
            expected = {(leaf.operation, leaf.clause) for leaf in result.compiled}
            actual = {(report.operation, report.clause) for report in result.reports}
            require(expected == actual and len(result.reports) == len(expected), 'missing/duplicate clause report')
            require(all(row.status in ('pass', 'fail', 'incomplete') for row in result.reports), 'unknown clause report status')
            status = 'fail' if any(row.status == 'fail' for row in result.reports) else 'incomplete' if any(row.status == 'incomplete' for row in result.reports) else 'pass'
            require(status == result.status, 'inconsistent phase result')
            statuses.append(status)
    return 'fail' if 'fail' in statuses else 'incomplete' if 'incomplete' in statuses else 'pass'


def leaf_validator(admission: Admission, leaf: CompiledLeaf, scope: PhaseScope,
                   trusted: TrustedEvidence, artifact_dir: Path, results: Path | None):
    """Bridge a protected controller to the existing TSF score/completion protocol.

    ``admission`` and ``scope`` must be from protected inputs, not validator config
    copied from candidate files. The caller owns append-only artifact storage.
    """
    require(leaf in compile_outcomes(admission, scope.decision), 'unknown/stale compiled leaf')
    report = evaluate_clause(admission, leaf.operation, leaf.clause, leaf.decision,
                             scope.candidate, scope.environment, trusted.observe(leaf, scope))
    artifact_dir.mkdir(parents=True, exist_ok=True)
    payload = {'id': leaf.id, 'candidate': scope.candidate, 'environment': scope.environment,
               'fingerprint': leaf.fingerprint, 'operation': leaf.operation, 'clause': leaf.clause,
               'phase': scope.decision, 'outcome': report.status,
               'contradictions': report.contradictions, 'incomplete': report.incomplete}
    artifact = artifact_dir / (digest(payload, 'clause-report').split(':', 1)[1] + '.json')
    body = json.dumps(payload, sort_keys=True) + '\n'
    if artifact.exists():
        require(artifact.read_text() == body, 'artifact digest collision')
    else:
        with artifact.open('x', encoding='utf-8') as output:
            output.write(body)
    if results is not None:
        result = {key: payload[key] for key in ('id', 'candidate', 'fingerprint', 'environment', 'outcome')}
        result['evidence'] = str(artifact)
        with results.open('a', encoding='utf-8') as output:
            output.write(json.dumps(result) + '\n')
    return float(report.status == 'pass'), []
