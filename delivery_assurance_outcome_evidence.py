"""Protected controller boundary for an Outcome Contracts decision.

Projects implement attestations against their trusted runner and receipt store; the
controller never trusts a candidate-provided receipt just because its shape is valid.
"""
from dataclasses import dataclass
import json
from pathlib import Path
from typing import Protocol

from delivery_assurance import GateError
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
    require(admission.full_inventory, 'full approved inventory required for completion')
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
               'contradictions': report.contradictions, 'incomplete': report.incomplete, 'observed_artifacts': report.evidence}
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


@dataclass(frozen=True)
class ApprovedInput:
    """Immutable execution inputs independently resolved by the controller."""
    issuer: str
    adapter_digest: str
    input_digest: str
    candidate_components: dict[str, str]


class ProtectedFileEvidence:
    """Read attested receipts from a controller-owned filesystem store.

    This store must not be writable by candidate code or ordinary runners. The
    issuer attests native outcomes before publishing; this class verifies scope,
    artifact integrity and definitions but does not by itself establish issuer trust.
    """

    def __init__(self, admission, root, approved_inputs, maximum_age_seconds, now, *, capability_validators=None):
        self.admission = admission
        self.root = Path(root).resolve(strict=True)
        require(self.root.is_dir(), 'protected receipt root is not a directory')
        self.approved_inputs = approved_inputs
        require(type(maximum_age_seconds) is int and maximum_age_seconds > 0, 'invalid receipt freshness')
        self.maximum_age_seconds = maximum_age_seconds
        self.now = now
        self.capability_validators = dict(capability_validators or {})

    @staticmethod
    def receipt_name(proof, scope):
        return digest([proof, scope.candidate, scope.environment, scope.decision], 'receipt-key').split(':', 1)[1] + '.json'

    def observe(self, leaf, scope):
        contract = self.admission.operations[leaf.operation]
        clause = next(row for row in contract['clauses'] if row['id'] == leaf.clause)
        names = {row['proof'] for row in clause['proofs'][scope.decision]}
        names.update(row['proof'] for row in clause['negative'] if self.admission.proofs[row['proof']]['decision'] == scope.decision)
        result = []
        for name in sorted(names):
            try:
                result.extend(self._observations(name, scope))
            except (GateError, OSError, ValueError, TypeError, KeyError, RecursionError):
                # Missing/invalid evidence remains incomplete, without substituting expected values.
                continue
        return tuple(result)

    def _observations(self, name, scope):
        from datetime import datetime
        import hashlib
        from delivery_assurance import FINGERPRINT, matches
        from delivery_assurance_outcomes import contained, read_document, versioned, mapping, identifiers, prose

        receipt = versioned(read_document(contained(self.root, self.receipt_name(name, scope))), (
            'receipt_id', 'issuer', 'proof', 'adapter', 'adapter_digest', 'definition', 'candidate', 'candidate_components',
            'environment', 'input_digest', 'selector', 'scenario', 'mode', 'run_id', 'phase', 'started_at', 'finished_at',
            'execution', 'observations', 'artifacts'), ('capabilities',))
        proof = self.admission.proofs[name]
        approved = self.approved_inputs[(scope, name)]
        expected = {'issuer': approved.issuer, 'adapter_digest': approved.adapter_digest, 'input_digest': approved.input_digest,
                    'candidate_components': approved.candidate_components, 'proof': name, 'adapter': proof['adapter'],
                    'definition': self.admission.definition_digests[name], 'candidate': scope.candidate,
                    'environment': scope.environment, 'selector': proof['selector'], 'scenario': proof['scenario'],
                    'mode': proof['mode'], 'phase': scope.decision, 'execution': 'completed'}
        require(all(receipt[key] == value for key, value in expected.items()), 'receipt scope/inputs mismatch')
        for field in ('definition', 'adapter_digest', 'input_digest'):
            require(matches(FINGERPRINT, receipt[field]), f'invalid {field}')
        prose(receipt['receipt_id']); prose(receipt['run_id'])
        started = datetime.fromisoformat(receipt['started_at'])
        finished = datetime.fromisoformat(receipt['finished_at'])
        now = self.now()
        require(started.tzinfo is not None and finished.tzinfo is not None and now.tzinfo is not None, 'receipt timestamp not timezone-aware')
        require(started <= finished <= now and (now - finished).total_seconds() <= self.maximum_age_seconds, 'receipt stale or invalid times')
        require(isinstance(receipt['artifacts'], dict) and receipt['artifacts'], 'missing artifacts')
        paths = {}
        for key, artifact in receipt['artifacts'].items():
            mapping(artifact, ('ref', 'sha256'))
            path = contained(self.root, artifact['ref'])
            require(path.is_file() and matches(FINGERPRINT, artifact['sha256']), 'artifact unavailable')
            with path.open('rb') as stream:
                actual = 'sha256:' + hashlib.file_digest(stream, 'sha256').hexdigest()
            require(actual == artifact['sha256'], 'artifact altered')
            paths[key] = str(path)
        capability_payloads = receipt.get('capabilities', {})
        required = set(proof.get('requires', ()))
        require(isinstance(capability_payloads, dict) and set(capability_payloads) == required, 'capability receipt mismatch')
        for capability in required:
            validator = self.capability_validators.get(capability)
            require(validator is not None and validator(proof, capability_payloads[capability], receipt, paths) is True,
                    f'unverified evidence capability {capability}')
        observations = []
        require(isinstance(receipt['observations'], list) and receipt['observations'], 'missing observations')
        ids = set()
        for row in receipt['observations']:
            mapping(row, ('id', 'outcome', 'assertion_definition', 'boundaries', 'evidence'))
            assertion = row['id']
            require(assertion in proof['assertions'] and assertion not in ids, 'unexpected/duplicate assertion')
            ids.add(assertion)
            require(row['outcome'] in ('pass', 'fail') and matches(FINGERPRINT, row['assertion_definition']), 'invalid assertion result')
            boundaries = identifiers(row['boundaries'])
            require(set(boundaries) == set(proof['observes']), 'observation boundary mismatch')
            pointers = identifiers(row['evidence'])
            require(set(pointers) <= paths.keys(), 'unknown observation artifact')
            observations.append(ObservedAssertion(receipt['proof'], assertion, receipt['definition'], receipt['candidate'],
                                                  receipt['environment'], receipt['phase'], row['assertion_definition'],
                                                  receipt['execution'], row['outcome'], boundaries,
                                                  ', '.join(paths[pointer] for pointer in pointers), tuple(sorted(required))))
        return observations
