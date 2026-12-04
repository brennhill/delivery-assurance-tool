"""Exact native pytest-case evidence for protected Outcome Contracts controllers.

The controller owns execution isolation, actual input/environment attestation and
protected storage. This adapter does not establish those authorities. It interprets
one completed framework-native test boundary (not arbitrary assertions in a test),
verifies the exact case and emits a write-once receipt for the existing store.
"""
from dataclasses import dataclass
from datetime import datetime, timezone
import hashlib
import json
import os
import signal
from pathlib import Path
import subprocess
import tempfile

from delivery_assurance import GateError, FINGERPRINT, matches
from delivery_assurance_outcome_evidence import ApprovedInput, PhaseScope, ProtectedFileEvidence
from delivery_assurance_outcomes import contained, digest, mapping, prose, require, versioned

ADAPTER = 'native-test-v1'
CAPABILITY = 'native-test-result-v1'


@dataclass(frozen=True)
class ExecutionInputs:
    """Actual immutable inputs independently resolved by the protected launcher."""
    candidate: str
    environment: str
    adapter_digest: str
    input_digest: str
    candidate_components: dict[str, str]


@dataclass(frozen=True)
class NativeRun:
    inputs: ExecutionInputs
    started_at: datetime
    finished_at: datetime
    returncode: int
    report: bytes
    log: bytes


def run_pytest_case(python, checkout: Path, selector, inputs: ExecutionInputs, *, timeout=60):
    """Run the native reporting recipe in an already isolated worker environment.

    The controller selects the interpreter and read-only/isolated candidate checkout;
    it must verify ExecutionInputs against the actual worker before invoking this.
    Nothing from an Outcome Contract is a shell command or environment override.
    """
    root = checkout.resolve(strict=True)
    parts = selector.split('::', 1)
    require(len(parts) == 2 and parts[0].endswith('.py') and not parts[0].startswith('-') and parts[1], 'exact pytest case required')
    require(contained(root, parts[0]).is_file(), 'missing exact native test source')
    require(type(timeout) is int and timeout > 0, 'invalid native test timeout')
    started = datetime.now(timezone.utc)
    with tempfile.TemporaryDirectory(prefix='native-outcome-') as directory:
        report = Path(directory) / 'report.json'
        log = Path(directory) / 'native.log'
        try:
            with log.open('wb') as output, subprocess.Popen(
                [str(python), '-m', 'pytest', '-p', 'delivery_assurance_native_pytest',
                 '--outcome-native-report', str(report), '-q', selector], cwd=root,
                stdout=output, stderr=subprocess.STDOUT, start_new_session=os.name == 'posix',
            ) as proc:
                try:
                    code = proc.wait(timeout=timeout)
                except (KeyboardInterrupt, subprocess.TimeoutExpired):
                    if os.name == 'posix':
                        try:
                            os.killpg(proc.pid, signal.SIGKILL)
                        except ProcessLookupError:
                            pass
                    else:
                        proc.kill()
                    raise
        except (OSError, KeyboardInterrupt, subprocess.TimeoutExpired) as error:
            raise GateError('native test execution incomplete') from error
        require(report.is_file() and report.stat().st_size <= 1_000_000, 'missing/oversized native report')
        require(log.stat().st_size <= 8_000_000, 'oversized native log')
        return NativeRun(inputs, started, datetime.now(timezone.utc), code, report.read_bytes(), log.read_bytes())


def exact_outcome(report, selector, returncode):
    from delivery_assurance import parse_json
    try:
        raw = versioned(parse_json(report.decode('utf-8')), ('events', 'exit_code'))
    except (UnicodeError, ValueError, RecursionError) as error:
        raise GateError('invalid native test report') from error
    require(type(raw['exit_code']) is int and raw['exit_code'] == returncode, 'native status mismatch')
    events = raw['events']
    require(isinstance(events, list) and len(events) == 3, 'missing or non-exact native case')
    for row, phase in zip(events, ('setup', 'call', 'teardown'), strict=True):
        mapping(row, ('selector', 'phase', 'outcome', 'assertion_failure', 'xfail'))
        require(row['selector'] == selector and row['phase'] == phase and row['xfail'] is False, 'native case identity or status mismatch')
        require(type(row['assertion_failure']) is bool, 'invalid native assertion status')
        if phase != 'call':
            require(row['outcome'] == 'passed' and not row['assertion_failure'], 'native setup/teardown incomplete')
    call = events[1]
    if returncode == 0 and call['outcome'] == 'passed' and call['assertion_failure'] is False:
        return 'pass'
    if returncode == 1 and call['outcome'] == 'failed' and call['assertion_failure'] is True:
        return 'fail'
    raise GateError('native assertion did not complete')


def assertion_definition(admission, name, checkout):
    """The case selector may differ; the approved oracle implementation must not."""
    proof = admission.proofs[name]
    files = {file: hashlib.sha256(contained(checkout, file).read_bytes()).hexdigest()
             for file in proof['definition_files']}
    require(files == admission.proof_inputs[name], 'native oracle files changed after admission')
    return digest({'selector': proof['selector'].split('[', 1)[0], 'assertion': proof['assertions'][0],
                   'files': files}, 'native-assertion')


def _write_once(path, payload):
    if path.exists():
        require(path.is_file() and path.read_bytes() == payload, 'conflicting protected receipt/artifact')
    else:
        with path.open('xb') as stream:
            stream.write(payload)


def _artifact(store, payload, suffix):
    sha = hashlib.sha256(payload).hexdigest()
    name = sha + suffix
    _write_once(contained(store, name), payload)
    return {'ref': name, 'sha256': 'sha256:' + sha}


def issue_native_receipt(admission, proof_name, scope: PhaseScope, approved: ApprovedInput,
                         run: NativeRun, checkout: Path, protected_store: Path, run_id):
    """Issue a receipt only after independently attested actual inputs and exact native result agree.

    The calling controller must prevent ordinary runner/candidate writes to the store.
    This API is not a candidate CLI and no test report authenticates its own scope.
    """
    proof = admission.proofs[proof_name]
    require(proof['adapter'] == ADAPTER and proof['decision'] == scope.decision, 'unsupported native adapter or phase')
    require(len(proof['assertions']) == 1, 'exact native test must be one approved assertion boundary')
    require(set(proof.get('requires', ())) <= {CAPABILITY}, 'unsupported native capability')
    require(run.inputs == ExecutionInputs(scope.candidate, scope.environment, approved.adapter_digest,
                                           approved.input_digest, approved.candidate_components), 'native execution inputs do not match approved scope')
    require(all(matches(FINGERPRINT, v) for v in (approved.adapter_digest, approved.input_digest)), 'invalid attested digest')
    require(run.started_at.tzinfo is not None and run.finished_at.tzinfo is not None and
            run.started_at <= run.finished_at <= datetime.now(timezone.utc), 'invalid native execution times')
    require(len(run.report) <= 1_000_000 and len(run.log) <= 8_000_000, 'oversized native evidence')
    outcome = exact_outcome(run.report, proof['selector'], run.returncode)
    oracle = assertion_definition(admission, proof_name, checkout)
    if proof['mode'] == 'negative-control':
        positive = admission.proofs[proof['control']['against']]
        require(positive['adapter'] == ADAPTER and positive['assertions'] == proof['assertions'] and
                positive['selector'] != proof['selector'] and oracle == assertion_definition(admission, proof['control']['against'], checkout),
                'exact control is not a distinct case of the same native oracle')
    store = protected_store.resolve(strict=True)
    require(store.is_dir(), 'missing protected evidence store')
    artifacts = {'native-report': _artifact(store, run.report, '.native.json'), 'native-log': _artifact(store, run.log, '.native.log')}
    payload = {'selector': proof['selector'], 'exit_code': run.returncode, 'outcome': outcome, 'report': 'native-report'}
    receipt = {'version': 1, 'receipt_id': digest([run_id, proof_name, scope.candidate, scope.environment, scope.decision], 'native-run'),
               'issuer': prose(approved.issuer), 'proof': proof_name, 'adapter': ADAPTER,
               'adapter_digest': run.inputs.adapter_digest, 'definition': admission.definition_digests[proof_name],
               'candidate': run.inputs.candidate, 'candidate_components': run.inputs.candidate_components,
               'environment': run.inputs.environment, 'input_digest': run.inputs.input_digest,
               'selector': proof['selector'], 'scenario': proof['scenario'], 'mode': proof['mode'],
               'run_id': prose(run_id), 'phase': scope.decision, 'started_at': run.started_at.isoformat(),
               'finished_at': run.finished_at.isoformat(), 'execution': 'completed',
               'observations': [{'id': proof['assertions'][0], 'outcome': outcome, 'assertion_definition': oracle,
                                 'boundaries': list(proof['observes']), 'evidence': ['native-report', 'native-log']}],
               'artifacts': artifacts}
    if CAPABILITY in proof.get('requires', ()):
        receipt['capabilities'] = {CAPABILITY: payload}
    target = contained(store, ProtectedFileEvidence.receipt_name(proof_name, scope))
    _write_once(target, (json.dumps(receipt, sort_keys=True) + '\n').encode())
    return target


def verify_native_capability(proof, payload, receipt, artifacts):
    """Protected capability verifier rechecks actual native report, not a boolean label."""
    mapping(payload, ('selector', 'exit_code', 'outcome', 'report'))
    require(payload['selector'] == proof['selector'] and proof['adapter'] == ADAPTER and
            payload['report'] in artifacts and type(payload['exit_code']) is int, 'native capability scope mismatch')
    path = Path(artifacts[payload['report']])
    require(path.stat().st_size <= 1_000_000, 'oversized native report')
    actual = exact_outcome(path.read_bytes(), payload['selector'], payload['exit_code'])
    require(actual == payload['outcome'] and len(receipt['observations']) == 1 and
            receipt['observations'][0]['outcome'] == actual, 'native capability result mismatch')
    return True
