"""Outcome contract admission and observed business-result counterexamples."""
import dataclasses
import json
from pathlib import Path
import tempfile
import unittest

from delivery_assurance import GateError
from delivery_assurance_criteria import Config, scan
from delivery_assurance_outcomes import load_catalog, plan_jobs, evaluate_clause, ObservedAssertion, compile_outcomes, policy_delta, read_document


class OutcomeTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        self.write('docs/goals/orders.md', '# Orders\n\n## Success criteria\n\n- **[orders.SC1]** The correct order exists.\n')
        self.write('tests/test_orders.py', '@pytest.mark.criterion("orders.SC1")\ndef test_order():\n    assert True\n')
        self.proofs = {}
        positive, negative = {}, []
        for phase in ('merge', 'pre-release'):
            base = {'adapter': 'native-test-v1', 'selector': 'tests/test_orders.py::test_order', 'scenario': 'correct',
                    'mode': 'positive', 'decision': phase, 'criteria': ['orders.SC1'], 'assertions': ['value'],
                    'observes': ['read'], 'dependencies': ['orders'], 'definition_files': ['tests/test_orders.py'],
                    'fixtures': ['fixture'], 'resource_profile': 'default'}
            self.proofs[phase] = base
            self.proofs[phase + '-bad'] = {**base, 'mode': 'negative-control', 'scenario': 'wrong',
                                          'selector': base['selector'] + '[wrong]',
                                          'control': {'against': phase, 'perturbation': 'successful wrong order'}}
            positive[phase] = [{'proof': phase, 'assertion': 'value'}]
            negative.append({'proof': phase + '-bad', 'assertion': 'value', 'against': phase})
        self.contract = {'version': 1, 'operation': 'orders.create', 'owner': 'orders', 'entrypoint': 'Create order',
                         'significance': ['durable'], 'boundaries': {'read': 'read stored order'},
                         'effects': {'order': 'new order'}, 'scenarios': {'correct': {'context': 'valid order', 'effects': ['order']}},
                         'clauses': [{'id': 'deliver', 'kind': 'outcome', 'scenario': 'correct', 'effects': ['order'],
                                      'expect': 'correct order', 'criteria': ['orders.SC1'], 'proofs': positive, 'negative': negative}]}
        self.catalog = {'version': 1, 'profile': 'deterministic-pilot-v1', 'operations': {'orders.create': {'system': 'orders',
                        'contract': 'contract.json', 'anchors': ['src/orders.py']}}, 'proof_registries': ['proofs.json'], 'exclusions': []}

    def write(self, name, text):
        path = self.root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)

    def admit(self, planning=False, approved_profile=None):
        for name, value in [('catalog', self.catalog), ('contract', self.contract), ('proofs', {'version': 1, 'proofs': self.proofs})]:
            self.write(name + '.json', json.dumps(value))
        return load_catalog(self.root / 'catalog.json', self.root, scan(Config(self.root)), planning=planning, approved_profile=approved_profile)

    def observations(self, admission):
        good = ObservedAssertion('merge', 'value', admission.definition_digests['merge'], 'candidate', 'environment',
                                 'merge', 'assertion-hash', 'completed', 'pass', ('read',), 'trusted artifact')
        bad = dataclasses.replace(good, proof='merge-bad', definition=admission.definition_digests['merge-bad'], outcome='fail')
        return good, bad

    def evaluate(self, admission, observations):
        return evaluate_clause(admission, 'orders.create', 'deliver', 'merge', 'candidate', 'environment', observations)

    def async_profile(self):
        import copy
        self.catalog['profile'] = 'significant-async-v1'
        profile = {'version': 1, 'id': 'significant-async-v1', 'phases': ['merge', 'pre-release'],
                   'obligations': {}, 'capabilities': {'native-test-v1': ['native-test-result-v1']}}
        self.contract['significance'].append('asynchronous')
        roles = ('admission', 'queue', 'dispatch', 'provider', 'publication', 'read')
        self.contract['boundaries'] = {role: role for role in roles}
        for proof in self.proofs.values():
            proof['observes'] = list(roles)
            proof['requires'] = ['native-test-result-v1']
            if proof['mode'] == 'positive':
                proof['selector'] += '[correct]'
        base = self.contract['clauses'][0]
        for clause_id, kind, selector in [*(('stale-' + role, 'invariant', 'test_race_' + role) for role in roles[:-1]),
                                          ('replay', 'recovery', 'test_replay')]:
            clause = copy.deepcopy(base)
            clause.update(id=clause_id, kind=kind)
            for phase, rows in clause['proofs'].items():
                name = clause_id + '-' + phase
                definition = copy.deepcopy(self.proofs[phase])
                definition['selector'] = f'tests/test_orders.py::{selector}[correct]'
                self.proofs[name] = definition
                rows[0]['proof'] = name
                bad = copy.deepcopy(self.proofs[phase + '-bad'])
                bad['selector'] = f'tests/test_orders.py::{selector}[wrong]'
                bad['control']['against'] = name
                self.proofs[name + '-bad'] = bad
                control = next(row for row in clause['negative'] if row['against'] == phase)
                control.update(proof=name + '-bad', against=name)
            self.contract['clauses'].append(clause)
        self.contract['concurrency'] = {
            'roles': {role: role for role in roles},
            'lifecycle': {'initial': 'queued', 'states': {'queued': 'accepted', 'done': 'published'},
                          'transitions': [{'from': 'queued', 'to': 'done', 'role': 'publication', 'condition': 'exact version'}]},
            'witness': {'type': 'FrozenOrderWitness', 'identity': {'version': {'type': 'Version', 'meaning': 'actual resource revision'}},
                        'metadata': {'label': {'type': 'str', 'meaning': 'display only'}}},
            'actual_use': {'roles': ['dispatch', 'provider', 'publication'], 'condition': 'validate actual version'},
            'publication': {'condition': 'version equals witness', 'transaction': 'conditional update'},
            'resolver': 'Order version owner',
            'interleavings': [{'id': role, 'pause': role, 'resume': resume, 'mutate': 'advance order version',
                               'persistence': 'SQLite transaction with committed mutation', 'clause': 'stale-' + role}
                              for role, resume in zip(roles[:-1], roles[1:])],
            'recovery': {'idempotency': 'unique child key', 'replay_clause': 'replay'}}
        return profile

    def test_significant_async_contract_requires_invariant_and_native_bindings(self):
        import copy
        profile = self.async_profile()
        self.write('tests/test_orders.py', '\n'.join('@pytest.mark.criterion("orders.SC1")\ndef ' + name + '():\n    assert True' for name in ('test_order', 'test_replay', *('test_race_' + role for role in self.contract['concurrency']['roles'] if role != 'read'))) + '\n')
        original = copy.deepcopy(self.contract)
        admission = self.admit(approved_profile=profile)
        self.assertIn('concurrency', admission.operations['orders.create'])
        from delivery_assurance_outcomes import admit, contract_lock
        inventory = {'version': 1, 'operations': {'orders.create': 'orders'},
                     'asynchronous_operations': ['orders.create']}
        findings = {'version': 1, 'open': []}
        admit(admission, inventory, contract_lock(admission), findings)
        with self.assertRaisesRegex(GateError, 'protected asynchronous inventory'):
            admit(admission, {**inventory, 'asynchronous_operations': []}, contract_lock(admission), findings)
        for description, mutate, expected in [
            ('missing contract', lambda c: c.pop('concurrency'), 'lacks concurrency'),
            ('reused race clause', lambda c: c['concurrency']['interleavings'][1].update(clause='stale-admission'), 'independent assertion'),
            ('missing role coverage', lambda c: c['concurrency']['interleavings'].pop(0), 'missing deterministic interleaving coverage'),
            ('wrong witness', lambda c: c['concurrency']['witness']['metadata'].update(c['concurrency']['witness']['identity']), 'overlaps metadata'),
            ('missing revalidation', lambda c: c['concurrency']['actual_use']['roles'].remove('publication'), 'publication validation'),
            ('missing conditional', lambda c: c['concurrency']['publication'].pop('condition'), 'missing fields'),
            ('wrong replay', lambda c: c['concurrency']['recovery'].update(replay_clause='deliver'), 'race/replay clause'),
        ]:
            with self.subTest(description=description):
                self.contract = copy.deepcopy(original)
                mutate(self.contract)
                with self.assertRaisesRegex(GateError, expected):
                    self.admit(approved_profile=profile)
        self.contract = original
        self.proofs['stale-admission-merge']['requires'] = []
        with self.assertRaises(GateError):
            self.admit(approved_profile=profile)

    @unittest.skipUnless(__import__('importlib').util.find_spec('pytest'), 'requires native pytest')
    def test_async_real_persistence_native_race_and_replay_controls(self):
        import sys
        from datetime import datetime, timezone
        from delivery_assurance_outcome_evidence import ApprovedInput, PhaseScope, ProtectedFileEvidence
        from delivery_assurance_outcome_native import (ExecutionInputs, run_pytest_case, issue_native_receipt,
                                                       verify_native_capability, CAPABILITY)
        profile = self.async_profile()
        modules = """import sqlite3
from dataclasses import dataclass
import pytest

@dataclass(frozen=True)
class Witness:
    version: int

def create_store(path):
    db = sqlite3.connect(path)
    db.executescript('CREATE TABLE orders (version INTEGER, result TEXT); INSERT INTO orders VALUES (1, NULL); CREATE TABLE child (id INTEGER UNIQUE);')
    return db

@pytest.fixture
def race(request, tmp_path):
    db = create_store(tmp_path / 'store.db')
    witness = Witness(db.execute('SELECT version FROM orders').fetchone()[0])
    # Deterministic pause after capture, then another transaction commits an edit.
    with sqlite3.connect(tmp_path / 'store.db') as concurrent:
        concurrent.execute('UPDATE orders SET version=2')
    # Resume using the immutable witness; the bad variant omits the condition.
    sql = 'UPDATE orders SET result=? WHERE version=?' if not request.param else 'UPDATE orders SET result=?'
    with db:
        db.execute(sql, ('stale', witness.version) if not request.param else ('stale',))
    actual = db.execute('SELECT version, result FROM orders').fetchone()
    db.close()
    assert actual[0] == 2
    return actual

@pytest.fixture
def replay(request, tmp_path):
    db = create_store(tmp_path / 'replay.db')
    with db:
        db.execute('INSERT INTO child VALUES (1)')
    # Lost response, recovery with same identity, deliberately bad variant changes it.
    with db:
        db.execute('INSERT OR IGNORE INTO child VALUES (?)', (2 if request.param else 1,))
    count = db.execute('SELECT count(*) FROM child').fetchone()[0]
    db.close()
    return count
"""
        simple = '\n@pytest.mark.criterion("orders.SC1")\ndef test_order():\n    assert True\n'
        source = modules + simple
        for role in self.contract['concurrency']['roles']:
            if role != 'read':
                source += f'\n@pytest.mark.criterion("orders.SC1")\n@pytest.mark.parametrize("race", [False, True], ids=["correct", "wrong"], indirect=True)\ndef test_race_{role}(race):\n    assert race == (2, None)\n'
        source += '\n@pytest.mark.criterion("orders.SC1")\n@pytest.mark.parametrize("replay", [False, True], ids=["correct", "wrong"], indirect=True)\ndef test_replay(replay):\n    assert replay == 1\n'
        scope = PhaseScope('candidate', 'environment', 'merge')
        fingerprint = 'sha256:' + 'b' * 64
        approved = ApprovedInput('protected-fixture', fingerprint, fingerprint, {'orders': 'git:fixture'})
        inputs = ExecutionInputs(scope.candidate, scope.environment, fingerprint, fingerprint, approved.candidate_components)
        for variant, oracle, expected in [('strict', source, 'pass'),
                                          ('wrong-accepted', source.replace('assert race == (2, None)', 'assert race[0] == 2'), 'fail')]:
            self.write('tests/test_orders.py', oracle)
            admission = self.admit(approved_profile=profile)
            store = self.root / variant
            store.mkdir()
            for clause in ('stale-dispatch', 'replay'):
                names = (clause + '-merge', clause + '-merge-bad')
                for name in names:
                    proof = admission.proofs[name]
                    run = run_pytest_case(sys.executable, self.root, proof['selector'], inputs)
                    issue_native_receipt(admission, name, scope, approved, run, self.root, store, variant + '-' + name)
                resolver = ProtectedFileEvidence(admission, store, {(scope, name): approved for name in names},
                                                  60, lambda: datetime.now(timezone.utc),
                                                  capability_validators={CAPABILITY: verify_native_capability})
                leaf = next(leaf for leaf in compile_outcomes(admission, 'merge') if leaf.clause == clause)
                observations = resolver.observe(leaf, scope)
                result = evaluate_clause(admission, 'orders.create', clause, 'merge', 'candidate', 'environment', observations)
                self.assertEqual(result.status, expected if clause == 'stale-dispatch' else 'pass')

    def resource_profile(self):
        import copy
        profile = {'version': 1, 'id': 'resource-safety-v1', 'phases': ['merge', 'pre-release'],
                   'obligations': {}, 'capabilities': {'native-test-v1': ['native-test-result-v1']}}
        self.catalog['profile'] = profile['id']
        self.contract['significance'].append('resource-intensive')
        roles = ('read', 'execution', 'admission', 'other-read', 'cancel', 'release')
        self.contract['boundaries'] = {role: role for role in roles}
        base_clause = self.contract['clauses'][0]
        for clause_id, observed in (
            ('scaling', ('execution',)),
            ('capacity', ('admission', 'execution')),
            ('responsive', ('admission', 'execution', 'other-read')),
            ('cancel-safe', ('execution', 'cancel', 'release')),
            ('input-limit', ('admission', 'execution')),
        ):
            clause = copy.deepcopy(base_clause)
            clause.update(id=clause_id, kind='invariant', expect=clause_id)
            for phase in profile['phases']:
                name = f'{clause_id}-{phase}'
                positive = {**self.proofs[phase], 'selector': f'tests/test_orders.py::test_{clause_id.replace("-", "_")}[correct]',
                            'definition_files': ['tests/test_orders.py', 'contract.json'], 'observes': list(observed),
                            'requires': ['native-test-result-v1']}
                self.proofs[name] = positive
                self.proofs[name + '-bad'] = {**positive, 'mode': 'negative-control', 'scenario': 'wrong',
                                             'selector': positive['selector'].replace('[correct]', '[wrong]'),
                                             'control': {'against': name, 'perturbation': 'unsafe resource policy'}}
                clause['proofs'][phase] = [{'proof': name, 'assertion': 'value'}]
            clause['negative'] = [{'proof': f'{clause_id}-{phase}-bad', 'assertion': 'value',
                                   'against': f'{clause_id}-{phase}'} for phase in profile['phases']]
            self.contract['clauses'].append(clause)
        self.contract['resources'] = {
            'input_processing': 'streaming',
            'workload': {'unit': 'bytes', 'sizes': [65536, 8388608], 'description': 'input payload size'},
            'limits': {'memory': {'metric': 'memory', 'unit': 'bytes', 'scope': 'peak traced Python allocation of one execution',
                                  'maximum': 524288, 'max_growth': 262144}},
            'max_concurrent_per_worker': 1,
            'execution_boundary': 'execution', 'scaling_clause': 'scaling',
            'admission': {'boundary': 'admission', 'clause': 'capacity'},
            'responsiveness': {'operation': 'health.read', 'boundary': 'other-read',
                               'max_elapsed_ms': 250, 'clause': 'responsive'},
            'cancellation': {'preserve_resources_until_execution_stops': True, 'boundary': 'cancel',
                             'release_boundary': 'release', 'clause': 'cancel-safe'},
        }
        source = Path(__file__).parent / 'fixtures' / 'resource_cases.py'
        self.write('tests/test_orders.py', source.read_text())
        return profile

    def test_resource_contract_admission_and_protected_applicability(self):
        import copy
        from delivery_assurance_outcomes import admit, contract_lock
        profile = self.resource_profile()
        admission = self.admit(approved_profile=profile)
        inventory = {'version': 1, 'operations': {'orders.create': 'orders'},
                     'resource_intensive_operations': ['orders.create'],
                     'cancellable_resource_operations': ['orders.create']}
        findings = {'version': 1, 'open': []}
        admit(admission, inventory, contract_lock(admission), findings)
        for field in ('resource_intensive_operations', 'cancellable_resource_operations'):
            with self.subTest(field=field), self.assertRaisesRegex(GateError, 'protected.*inventory'):
                admit(admission, {**inventory, field: []}, contract_lock(admission), findings)
        contract = copy.deepcopy(self.contract)
        self.contract['significance'].remove('resource-intensive')
        self.contract.pop('resources')
        removed = self.admit(approved_profile=profile)
        with self.assertRaisesRegex(GateError, 'protected resource_intensive_operations inventory'):
            admit(removed, inventory, contract_lock(removed), findings)
        for mutate, expected in [
            (lambda c: c.pop('resources'), 'resource-intensive classification'),
            (lambda c: c['resources']['workload'].update(sizes=[65536]), 'at least two'),
            (lambda c: c['resources']['workload'].update(sizes=[8388608, 65536]), 'strictly increasing'),
            (lambda c: c['resources']['limits']['memory'].update(maximum=True), 'expected integer'),
            (lambda c: c['resources']['limits']['memory'].update(unit='seconds'), 'incompatible'),
            (lambda c: c['resources']['limits']['memory'].update(max_growth=999999), 'growth exceeds'),
            (lambda c: c['resources'].update(max_concurrent_per_worker=0), 'per-worker'),
            (lambda c: c['resources'].update(input_processing='bounded'), 'maximum input'),
            (lambda c: c['resources']['admission'].update(clause='scaling'), 'independent assertion'),
            (lambda c: c['resources']['responsiveness'].update(operation='orders.create'), 'unrelated operation'),
            (lambda c: c['resources']['cancellation'].update(preserve_resources_until_execution_stops=False), 'preserve resources'),
        ]:
            self.contract = copy.deepcopy(contract)
            mutate(self.contract)
            with self.subTest(expected=expected), self.assertRaisesRegex(GateError, expected):
                self.admit(approved_profile=profile)
        self.contract = copy.deepcopy(contract)
        self.contract['resources']['input_processing'] = 'bounded'
        self.contract['resources']['workload'].update(max_input_units=8388608, input_limit_clause='input-limit')
        bounded = self.admit(approved_profile=profile)
        self.assertNotEqual(contract_lock(bounded), contract_lock(admission))
        self.assertNotEqual(bounded.definition_digests['scaling-merge'], admission.definition_digests['scaling-merge'])
        with self.assertRaisesRegex(GateError, 'approved lock'):
            admit(bounded, inventory, contract_lock(admission), findings)
        self.contract = copy.deepcopy(contract)
        self.contract['resources']['cancellation'] = {'not_applicable': 'synchronous uninterruptible computation'}
        no_cancel = self.admit(approved_profile=profile)
        with self.assertRaisesRegex(GateError, 'protected cancellable_resource_operations'):
            admit(no_cancel, inventory, contract_lock(no_cancel), findings)
        admit(no_cancel, {**inventory, 'cancellable_resource_operations': []}, contract_lock(no_cancel), findings)
        self.contract = contract
        for name, mutate, expected in [
            ('capacity-merge', lambda p: p.update(requires=[]), 'nonempty identifier'),
            ('capacity-merge', lambda p: p.pop('requires'), 'mismatched control capabilities'),
            ('capacity-merge', lambda p: p['definition_files'].remove('contract.json'), 'budget not bound'),
            ('scaling-merge-bad', lambda p: p.update(selector='tests/test_orders.py::test_capacity[wrong]'), 'same native oracle'),
        ]:
            original = copy.deepcopy(self.proofs[name])
            mutate(self.proofs[name])
            with self.subTest(expected=expected), self.assertRaisesRegex(GateError, expected):
                self.admit(approved_profile=profile)
            self.proofs[name] = original

    def test_resource_contract_real_native_positive_and_counterexamples(self):
        import sys
        from datetime import datetime, timezone
        from delivery_assurance_outcome_evidence import ApprovedInput, PhaseScope, ProtectedFileEvidence
        from delivery_assurance_outcome_native import (ExecutionInputs, run_pytest_case, issue_native_receipt,
                                                       verify_native_capability, CAPABILITY)
        profile = self.resource_profile()
        self.contract['resources']['input_processing'] = 'bounded'
        self.contract['resources']['workload'].update(max_input_units=8388608, input_limit_clause='input-limit')
        admission = self.admit(approved_profile=profile)
        scope = PhaseScope('candidate', 'environment', 'merge')
        fingerprint = 'sha256:' + 'b' * 64
        approved = ApprovedInput('protected-fixture', fingerprint, fingerprint, {'orders': 'git:fixture'})
        inputs = ExecutionInputs(scope.candidate, scope.environment, fingerprint, fingerprint, approved.candidate_components)
        store = self.root / 'evidence'
        store.mkdir()
        for clause in ('scaling', 'capacity', 'responsive', 'cancel-safe', 'input-limit'):
            names = (clause + '-merge', clause + '-merge-bad')
            for name in names:
                run = run_pytest_case(sys.executable, self.root, admission.proofs[name]['selector'], inputs)
                issue_native_receipt(admission, name, scope, approved, run, self.root, store, name)
            resolver = ProtectedFileEvidence(admission, store, {(scope, name): approved for name in names},
                                              60, lambda: datetime.now(timezone.utc),
                                              capability_validators={CAPABILITY: verify_native_capability})
            leaf = next(leaf for leaf in compile_outcomes(admission, 'merge') if leaf.clause == clause)
            observations = resolver.observe(leaf, scope)
            self.assertEqual({row.outcome for row in observations}, {'pass', 'fail'}, clause)
            result = evaluate_clause(admission, 'orders.create', clause, 'merge', 'candidate', 'environment', observations)
            self.assertEqual(result.status, 'pass', clause)
            bad = next(row for row in observations if row.outcome == 'fail')
            # A genuine missing observation is incomplete, never a passed limit.
            complete = tuple(row for row in observations if row is not bad)
            self.assertEqual(evaluate_clause(admission, 'orders.create', clause, 'merge', 'candidate', 'environment', complete).status,
                             'incomplete', clause)

    def completion_profile(self):
        import copy
        profile = {'version': 1, 'id': 'completion-v1', 'phases': ['merge', 'pre-release'],
                   'obligations': {}, 'capabilities': {'native-test-v1': ['native-test-result-v1']},
                   'completion_required': True}
        self.catalog['profile'] = profile['id']
        completion = {}
        for role, kind in {'outcome': 'outcome', 'partial': 'partial', 'failure': 'failure',
                           'recovery': 'recovery', 'preservation': 'preservation',
                           'cancelled': 'failure', 'superseded': 'failure'}.items():
            clause = copy.deepcopy(self.contract['clauses'][0])
            clause.update(id=role, kind=kind)
            for phase in profile['phases']:
                name = role + '-' + phase
                positive = {**self.proofs[phase], 'selector': 'tests/test_orders.py::test_order[correct]',
                            'requires': ['native-test-result-v1']}
                self.proofs[name] = positive
                self.proofs[name + '-bad'] = {**positive, 'selector': 'tests/test_orders.py::test_order[wrong]',
                    'mode': 'negative-control', 'scenario': 'wrong',
                    'control': {'against': name, 'perturbation': 'bypass owner completion'}}
                clause['proofs'][phase] = [{'proof': name, 'assertion': 'value'}]
            clause['negative'] = [{'proof': role + '-' + p + '-bad', 'assertion': 'value',
                                  'against': role + '-' + p} for p in profile['phases']]
            completion[role] = clause
        self.contract['clauses'] = list(completion.values())
        self.contract['enforcement'] = {'version': 1, 'terminal': {
            'success': ['src/orders.py#complete'], 'incomplete': ['src/orders.py#retry'],
            'predicate': 'src/orders.py#validate', 'publisher': 'src/orders.py#publish',
            'witness': 'src/orders.py#_VerifiedCompletion', 'boundary': 'read',
            'writes': ['src/orders.py#commit_complete'],
            'clauses': {kind: kind for kind in completion}}}
        self.proofs = {k: v for k, v in self.proofs.items()
                       if k not in ('merge', 'merge-bad', 'pre-release', 'pre-release-bad')}
        return profile

    def test_completion_profile_requires_binding_and_protected_findings(self):
        from delivery_assurance_outcomes import admit, contract_lock, completion_bindings
        profile = self.completion_profile()
        admission = self.admit(approved_profile=profile)
        inventory = {'version': 1, 'operations': {'orders.create': 'orders'}}
        lock = contract_lock(admission)
        binding = completion_bindings(admission)['orders.create']
        self.assertEqual(binding['terminal']['success'], ['src/orders.py#complete'])
        for value in ({}, {'orders.create': 'stale'}):
            with self.assertRaisesRegex(GateError, 'missing or stale completion'):
                admit(admission, inventory, lock, {'version': 1, 'open': [], 'completion': value})
        admit(admission, inventory, lock, {'version': 1, 'open': [],
              'completion': {'orders.create': binding['definition']}})
        self.contract.pop('enforcement')
        with self.assertRaisesRegex(GateError, 'completion enforcement required'):
            self.admit(approved_profile=profile)

    def test_completion_binding_rejects_missing_obligation_and_wrong_oracle(self):
        profile = self.completion_profile()
        terminal = self.contract['enforcement']['terminal']
        terminal['clauses']['recovery'] = 'partial'
        with self.assertRaisesRegex(GateError, 'terminal states require distinct clauses'):
            self.admit(approved_profile=profile)
        terminal['clauses']['recovery'] = 'recovery'
        terminal['publisher'] = '../escape.py#publish'
        with self.assertRaisesRegex(GateError, 'invalid completion symbol'):
            self.admit(approved_profile=profile)
        terminal['publisher'] = 'src/orders.py#publish'
        self.proofs['outcome-merge-bad']['selector'] = 'tests/test_orders.py::test_other[wrong]'
        self.write('tests/test_orders.py', '@pytest.mark.criterion("orders.SC1")\ndef test_order():\n    assert True\n@pytest.mark.criterion("orders.SC1")\ndef test_other():\n    assert False\n')
        with self.assertRaisesRegex(GateError, 'same native oracle'):
            self.admit(approved_profile=profile)

    def test_completion_native_receipts_reject_healthy_but_incomplete_publication(self):
        import sys
        from datetime import datetime, timezone
        from delivery_assurance_outcome_evidence import ApprovedInput, PhaseScope, ProtectedFileEvidence
        from delivery_assurance_outcome_native import (ExecutionInputs, run_pytest_case, issue_native_receipt,
                                                       verify_native_capability, CAPABILITY)
        profile = self.completion_profile()
        self.write('tests/test_orders.py', """import sqlite3
import pytest

@pytest.mark.criterion("orders.SC1")
@pytest.mark.parametrize('bypass', [False, True], ids=['correct', 'wrong'])
def test_order(tmp_path, bypass):
    database = tmp_path / 'orders.db'
    with sqlite3.connect(database) as db:
        db.executescript("CREATE TABLE units(id TEXT PRIMARY KEY); CREATE TABLE status(done INT); INSERT INTO status VALUES(0)")
        db.executemany("INSERT INTO units VALUES(?)", [(x,) for x in ('a', 'b', 'c')])
        actual = {row[0] for row in db.execute("SELECT id FROM units")}
        if bypass or actual == {'a','b','c','d'}:
            db.execute("UPDATE status SET done=1")
    with sqlite3.connect(database) as db:
        partial = (db.execute("SELECT done FROM status").fetchone()[0], tuple(row[0] for row in db.execute("SELECT id FROM units ORDER BY id")))
        db.execute("INSERT INTO units VALUES('d')")
        actual = {row[0] for row in db.execute("SELECT id FROM units")}
        if actual == {'a','b','c','d'}:
            db.execute("UPDATE status SET done=1")
        final = (db.execute("SELECT done FROM status").fetchone()[0], tuple(row[0] for row in db.execute("SELECT id FROM units ORDER BY id")))
    assert (partial, final) == ((0, ('a','b','c')), (1, ('a','b','c','d')))
""")
        admission = self.admit(approved_profile=profile)
        scope = PhaseScope('candidate', 'environment', 'merge')
        fingerprint = 'sha256:' + 'b' * 64
        approved = ApprovedInput('protected-fixture', fingerprint, fingerprint, {'orders': 'git:fixture'})
        inputs = ExecutionInputs(scope.candidate, scope.environment, fingerprint, fingerprint, approved.candidate_components)
        store = self.root / 'evidence'
        store.mkdir()
        names = ('outcome-merge', 'outcome-merge-bad')
        for name in names:
            run = run_pytest_case(sys.executable, self.root, admission.proofs[name]['selector'], inputs)
            issue_native_receipt(admission, name, scope, approved, run, self.root, store, name)
        resolver = ProtectedFileEvidence(admission, store, {(scope, name): approved for name in names},
                                         60, lambda: datetime.now(timezone.utc),
                                         capability_validators={CAPABILITY: verify_native_capability})
        leaf = next(leaf for leaf in compile_outcomes(admission, 'merge') if leaf.clause == 'outcome')
        observations = resolver.observe(leaf, scope)
        self.assertEqual({row.outcome for row in observations}, {'pass', 'fail'})
        self.assertEqual(evaluate_clause(admission, 'orders.create', 'outcome', 'merge', 'candidate',
                                         'environment', observations).status, 'pass')
        self.assertEqual(evaluate_clause(admission, 'orders.create', 'outcome', 'merge', 'candidate',
                                         'environment', observations[:1]).status, 'incomplete')

    def test_plan_requires_positive_and_same_assertion_control(self):
        admission = self.admit()
        self.assertEqual(set(plan_jobs(admission, 'merge', 'candidate', 'environment')['jobs']), {'merge', 'merge-bad'})
        self.assertEqual(self.evaluate(admission, self.observations(admission)).status, 'pass')

    def test_wrong_result_cannot_pass_despite_completed_execution(self):
        admission = self.admit()
        good, bad = self.observations(admission)
        report = self.evaluate(admission, [dataclasses.replace(good, outcome='fail'), bad])
        self.assertEqual(report.status, 'fail')
        self.assertIn('positive rejected', report.contradictions[0])
        report = self.evaluate(admission, [good, dataclasses.replace(bad, outcome='pass')])
        self.assertEqual(report.status, 'fail')
        self.assertIn('accepted counterexample', report.contradictions[0])

    def test_control_failure_without_same_assertion_is_incomplete(self):
        admission = self.admit()
        good, bad = self.observations(admission)
        for variation in [dataclasses.replace(bad, assertion_definition='other'), dataclasses.replace(bad, execution='timeout'),
                          dataclasses.replace(bad, candidate='old'), dataclasses.replace(bad, environment='wrong')]:
            self.assertEqual(self.evaluate(admission, [good, variation]).status, 'incomplete')
        self.assertEqual(self.evaluate(admission, [good, bad, bad]).status, 'incomplete')
        self.assertEqual(self.evaluate(admission, [good]).status, 'incomplete')

    def test_failure_and_missing_evidence_are_both_retained(self):
        admission = self.admit()
        good, _ = self.observations(admission)
        report = self.evaluate(admission, [dataclasses.replace(good, outcome='fail')])
        self.assertEqual(report.status, 'fail')
        self.assertTrue(report.incomplete)
        self.assertTrue(report.contradictions)

    def test_missing_control_and_coverage_rejected(self):
        self.contract['clauses'][0]['negative'].pop()
        with self.assertRaisesRegex(GateError, 'unqualified'):
            self.admit()
        self.contract['clauses'][0]['negative'].append({'proof': 'pre-release-bad', 'assertion': 'value', 'against': 'pre-release'})
        self.contract['effects']['untested'] = 'also effects'
        self.contract['scenarios']['correct']['effects'].append('untested')
        with self.assertRaisesRegex(GateError, 'uncovered'):
            self.admit()

    def test_planning_reports_unimplemented_selector_but_jobs_refuse(self):
        self.write('tests/test_orders.py', 'def renamed(): pass\n')
        self.assertTrue(self.admit(planning=True).missing_selectors)
        with self.assertRaisesRegex(GateError, 'unresolved native'):
            self.admit()

    def test_definition_change_invalidates_receipt(self):
        first = self.admit()
        observations = self.observations(first)
        self.write('tests/test_orders.py', '@pytest.mark.criterion("orders.SC1")\ndef test_order():\n    assert 1 == 2\n')
        second = self.admit()
        self.assertNotEqual(first.definition_digests, second.definition_digests)
        self.assertEqual(self.evaluate(second, observations).status, 'incomplete')

    def test_policy_preview_preserves_existing_criteria_and_decisions(self):
        admission = self.admit()
        leaves = compile_outcomes(admission, 'merge')
        self.assertEqual(len(leaves), 1)
        self.assertTrue(leaves[0].id.startswith('OUTEVAL-'))
        existing = {'version': 1, 'decisions': {'merge': {'CRITEVAL-ORDERS_SC1': 'old'}, 'release': {'manual': 'existing'}}}
        merged = policy_delta(existing, leaves, 'merge')
        self.assertEqual(merged['decisions']['merge'][leaves[0].id], leaves[0].fingerprint)
        self.assertEqual(merged['decisions']['merge']['CRITEVAL-ORDERS_SC1'], 'old')
        self.assertEqual(merged['decisions']['release'], existing['decisions']['release'])
        with self.assertRaisesRegex(GateError, 'retirement'):
            policy_delta(merged, (), 'merge')

    def test_yaml_json_authoring_equivalence_and_invalid_yaml(self):
        import yaml
        first = self.admit()
        self.catalog['operations']['orders.create']['contract'] = 'contract.yaml'
        self.catalog['proof_registries'] = ['proofs.yaml']
        self.write('contract.yaml', yaml.safe_dump(self.contract))
        self.write('proofs.yaml', yaml.safe_dump(json.loads(json.dumps({'version': 1, 'proofs': self.proofs}))))
        second = self.admit()
        self.assertEqual(compile_outcomes(first, 'merge'), compile_outcomes(second, 'merge'))
        for source in ['a: 1\na: 2', 'a: &anchor 1\nb: *anchor', 'a: yes', 'a: 2026-01-01', 'a: .nan', 'a: !!str yes', 'a: 1\n---\nb: 2']:
            self.write('bad.yaml', source)
            with self.assertRaises(GateError):
                read_document(self.root / 'bad.yaml')

    def test_phase_completion_and_leaf_bridge_use_same_scope(self):
        from delivery_assurance_outcome_evidence import PhaseScope, verify_phase, complete, leaf_validator
        admission = self.admit()
        initial = self.observations(admission)

        class Adapter:
            def observe(self, leaf, scope):
                if scope.decision == 'merge':
                    return initial
                return tuple(dataclasses.replace(row, proof=row.proof.replace('merge', 'pre-release'),
                                                 definition=admission.definition_digests[row.proof.replace('merge', 'pre-release')],
                                                 phase='pre-release', environment='integrated') for row in initial)

        adapter = Adapter()
        merge = PhaseScope('candidate', 'environment', 'merge')
        release = PhaseScope('candidate', 'integrated', 'pre-release')
        first, second = (verify_phase(admission, scope, adapter) for scope in (merge, release))
        environments = {'merge': 'environment', 'pre-release': 'integrated'}
        self.assertEqual(complete(admission, 'candidate', environments, [first, second]), 'pass')
        self.assertEqual(complete(admission, 'other-candidate', environments, [first, second]), 'incomplete')
        with self.assertRaises(GateError):
            complete(admission, 'candidate', environments, [first, first])
        with self.assertRaises(GateError):
            complete(admission, 'candidate', environments, [first, dataclasses.replace(second, reports=())])
        result_path = self.root / 'results.jsonl'
        score, errors = leaf_validator(admission, first.compiled[0], merge, adapter, self.root / 'artifacts', result_path)
        self.assertEqual((score, errors), (1.0, []))
        actual = json.loads(result_path.read_text())
        self.assertEqual(actual['fingerprint'], first.compiled[0].fingerprint)
        self.assertEqual(actual['outcome'], 'pass')
        self.assertTrue(Path(actual['evidence']).is_file())

    def test_protected_admission_rejects_missing_inventory_or_unapproved_changes(self):
        from delivery_assurance_outcomes import admit, contract_lock
        admission = self.admit()
        inventory = {'version': 1, 'operations': {'orders.create': 'orders'}}
        lock = contract_lock(admission)
        findings = {'version': 1, 'open': []}
        self.assertIs(admit(admission, inventory, lock, findings), admission)
        for changed in [{'version': 1, 'operations': {'orders.create': 'wrong'}},
                        {'version': 1, 'operations': {'orders.create': 'orders', 'orders.cancel': 'orders'}}]:
            with self.assertRaises(GateError):
                admit(admission, changed, lock, findings)
        with self.assertRaisesRegex(GateError, 'findings'):
            admit(admission, inventory, lock, {'version': 1, 'open': ['SEM-01']})
        self.contract['clauses'][0]['expect'] = 'different intended meaning'
        with self.assertRaisesRegex(GateError, 'approved lock'):
            admit(self.admit(), inventory, lock, findings)

    def test_protected_receipt_store_validates_scope_issuer_and_artifacts(self):
        from datetime import datetime, timezone
        from delivery_assurance_outcome_evidence import ApprovedInput, PhaseScope, ProtectedFileEvidence, verify_phase
        import hashlib
        admission = self.admit()
        scope = PhaseScope('candidate', 'environment', 'merge')
        fingerprint = 'sha256:' + 'a' * 64
        approved = ApprovedInput('controller', fingerprint, fingerprint, {'orders': 'git:commit'})
        store = self.root / 'protected-store'
        store.mkdir()
        artifact = store / 'native-report.txt'
        artifact.write_text('Native report from trusted runner')
        evidence_hash = 'sha256:' + hashlib.sha256(artifact.read_bytes()).hexdigest()
        inputs = {}
        receipts = {}
        for name, outcome in [('merge', 'pass'), ('merge-bad', 'fail')]:
            inputs[(scope, name)] = approved
            proof = admission.proofs[name]
            receipt = {'version': 1, 'receipt_id': name, 'issuer': approved.issuer, 'proof': name, 'adapter': proof['adapter'],
                       'adapter_digest': fingerprint, 'definition': admission.definition_digests[name], 'candidate': scope.candidate,
                       'candidate_components': approved.candidate_components, 'environment': scope.environment, 'input_digest': fingerprint,
                       'selector': proof['selector'], 'scenario': proof['scenario'], 'mode': proof['mode'], 'run_id': 'run', 'phase': scope.decision,
                       'started_at': '2026-12-04T12:00:00+00:00', 'finished_at': '2026-12-04T12:00:01+00:00', 'execution': 'completed',
                       'observations': [{'id': 'value', 'outcome': outcome, 'assertion_definition': fingerprint,
                                         'boundaries': ['read'], 'evidence': ['native']}],
                       'artifacts': {'native': {'ref': artifact.name, 'sha256': evidence_hash}}}
            path = store / ProtectedFileEvidence.receipt_name(name, scope)
            path.write_text(json.dumps(receipt))
            receipts[name] = (path, receipt)
        adapter = ProtectedFileEvidence(admission, store, inputs, 60, lambda: datetime(2026, 12, 4, 12, 0, 30, tzinfo=timezone.utc))
        self.assertEqual(verify_phase(admission, scope, adapter).status, 'pass')
        path, receipt = receipts['merge']
        for change in [{'issuer': 'candidate'}, {'input_digest': 'sha256:' + 'b' * 64}, {'phase': 'pre-release'},
                       {'finished_at': '2026-12-04T11:00:00+00:00'}]:
            path.write_text(json.dumps({**receipt, **change}))
            self.assertEqual(verify_phase(admission, scope, adapter).status, 'incomplete')
        path.write_text(json.dumps(receipt))
        artifact.write_text('tampered report')
        self.assertEqual(verify_phase(admission, scope, adapter).status, 'incomplete')

    def test_generated_graph_preview_has_native_validator_and_existing_criterion_parent(self):
        from delivery_assurance_outcomes import graph_preview
        admission = self.admit()
        leaf, = compile_outcomes(admission, 'merge')
        item = graph_preview(admission, 'merge')[leaf.id]
        self.assertIn('type: outcome_evidence', item['item'])
        self.assertIn(leaf.fingerprint, item['item'])
        self.assertEqual(item['parents'], leaf.criterion_claims)
        self.assertTrue(item['parents'][0].startswith('CRIT-'))

    @unittest.skipUnless(__import__('shutil').which('trudag'), 'requires real TSF CLI')
    def test_native_tsf_gate_scores_generated_outcome_leaf(self):
        import os
        import shutil
        import subprocess
        import sys
        from examples import demo
        from delivery_assurance_outcomes import graph_preview, publish_graph, contract_lock
        admission = self.admit()
        leaf, = compile_outcomes(admission, 'merge')
        preview = graph_preview(admission, 'merge')[leaf.id]
        workspace = self.root / 'tsf'
        workspace.mkdir()
        claim, = preview['parents']
        (workspace / f'{claim}.md').write_text('---\nnormative: true\n---\n\nThe correct order exists.\n')
        module_path = Path(__file__).resolve().parents[1]
        extension = workspace / '.dotstop_extensions'
        extension.mkdir()
        # Protected fixture controller: observations are generated by the same native
        # assertion against correct/wrong data, not by reading a candidate success flag.
        extension.joinpath('validators.py').write_text(f'''import os
import sys
from pathlib import Path
sys.path.insert(0, {str(module_path)!r})
from delivery_assurance_criteria import Config, scan
from delivery_assurance_outcomes import load_catalog, compile_outcomes, ObservedAssertion
from delivery_assurance_outcome_evidence import PhaseScope, leaf_validator
from trudag.dotstop.core.validator import yaml
root = Path({str(self.root)!r})
admission = load_catalog(root / 'catalog.json', root, scan(Config(root)))
class NativeFixtureAdapter:
    def observe(self, leaf, scope):
        rows = []
        for name, delivered in [('merge', 'expected'), ('merge-bad', (root / 'counterexample.txt').read_text())]:
            try:
                assert delivered == 'expected'
                outcome = 'pass'
            except AssertionError:
                outcome = 'fail'
            rows.append(ObservedAssertion(name, 'value', admission.definition_digests[name], scope.candidate,
                         scope.environment, scope.decision, 'single-native-assertion', 'completed', outcome, ('read',), 'fixture-native-assertion'))
        return tuple(rows)
def outcome_evidence(configuration: dict[str, yaml]) -> tuple[float, list[Exception | Warning]]:
    scope = PhaseScope('candidate', 'environment', 'merge')
    leaf = next(row for row in compile_outcomes(admission, scope.decision) if row.id == configuration['id'])
    return leaf_validator(admission, leaf, scope, NativeFixtureAdapter(), root / 'artifacts', Path(os.environ['DELIVERY_ASSURANCE_RESULTS_FILE']))
''')
        trudag = shutil.which('trudag')
        demo.run(workspace, 'git', 'init', '-q', '-b', 'main')
        demo.run(workspace, trudag, 'init')
        demo.run(workspace, trudag, 'manage', 'add-item', f'{claim}.md')
        demo.run(workspace, trudag, 'manage', 'set-item', claim)
        policy = self.root / 'policy.json'
        policy.write_text(json.dumps({'version': 1, 'decisions': {}}))
        inventory = {'version': 1, 'operations': {'orders.create': 'orders'}}
        findings = {'version': 1, 'open': []}
        self.assertEqual(publish_graph(admission, inventory, contract_lock(admission), findings,
                                       'orders', workspace, policy, 'merge', trudag=trudag), (leaf.id,))
        demo.run(workspace, 'git', 'add', '.')
        demo.run(workspace, 'git', '-c', 'user.name=Integration', '-c', 'user.email=integration@example.invalid',
                 '-c', 'commit.gpgsign=false', 'commit', '-qm', 'Outcome graph')
        command = [sys.executable, str(module_path / 'delivery_assurance.py'), '--workspace', str(workspace),
                   '--policy', str(policy), '--candidate', 'candidate', '--environment', 'environment',
                   '--decision', 'merge', '--log-dir', str(self.root / 'gate-logs'), '--trudag', trudag]
        for counterexample, expected in [('wrong', 0), ('expected', 1)]:
            self.write('counterexample.txt', counterexample)
            result = subprocess.run(command, capture_output=True, text=True, check=False)
            self.assertEqual(result.returncode, expected, result.stderr)

    def test_graph_check_fails_closed_on_stale_policy_and_item(self):
        from delivery_assurance_outcomes import check_graph, graph_preview
        admission = self.admit()
        leaf, = compile_outcomes(admission, 'merge')
        item = graph_preview(admission, 'merge')[leaf.id]
        workspace = self.root / 'graph'
        workspace.mkdir()
        path = workspace / f'{leaf.id}.md'
        path.write_text(item['item'])
        for claim in item['parents']:
            (workspace / f'{claim}.md').write_text('Existing criterion claim')
        policy = policy_delta({'version': 1, 'decisions': {}}, (leaf,), 'merge')
        self.assertEqual(check_graph(admission, 'orders', workspace, policy, 'merge'), (leaf.id,))
        path.write_text('stale item')
        with self.assertRaisesRegex(GateError, 'stale/missing generated'):
            check_graph(admission, 'orders', workspace, policy, 'merge')
        path.write_text(item['item'])
        policy['decisions']['merge'][leaf.id] = 'old'
        with self.assertRaisesRegex(GateError, 'stale/missing/extra'):
            check_graph(admission, 'orders', workspace, policy, 'merge')

    def test_protected_profile_obligation_capability_and_lock(self):
        from delivery_assurance_outcomes import admit, contract_lock
        self.catalog['profile'] = 'product-v1'
        profile = {'version': 1, 'id': 'product-v1', 'phases': ['merge', 'pre-release'],
                   'obligations': {'read-result': {'kind': 'outcome', 'boundary': 'read', 'capability': 'native-test-result-v1'},
                                   'no-partial': {'kind': 'partial'}},
                   'capabilities': {'native-test-v1': ['native-test-result-v1']}}
        for proof in self.proofs.values():
            proof['requires'] = ['native-test-result-v1']
        with self.assertRaisesRegex(GateError, 'profile'):
            self.admit()
        with self.assertRaisesRegex(GateError, 'no-partial'):
            self.admit(approved_profile=profile)
        self.contract['dispositions'] = [{'obligation': 'no-partial', 'status': 'not_applicable',
                                         'reason': 'pure atomic operation', 'approval': 'owner-review-1'}]
        admission = self.admit(approved_profile=profile)
        lock = contract_lock(admission)
        inventory = {'version': 1, 'operations': {'orders.create': 'orders'}}
        self.assertIs(admit(admission, inventory, lock, {'version': 1, 'open': []}), admission)
        good, bad = self.observations(admission)
        self.assertEqual(self.evaluate(admission, (good, bad)).status, 'incomplete')
        self.assertEqual(self.evaluate(admission, tuple(dataclasses.replace(row, capabilities=('native-test-result-v1',))
                                                        for row in (good, bad))).status, 'pass')
        profile['obligations']['no-partial']['boundary'] = 'persistence'
        changed = self.admit(approved_profile=profile)
        with self.assertRaisesRegex(GateError, 'approved lock'):
            admit(changed, inventory, lock, {'version': 1, 'open': []})

    def test_affected_selection_requires_full_admission_and_shared_dependencies(self):
        from delivery_assurance_outcomes import select_affected, contract_lock
        for proof in self.proofs.values():
            proof['dependencies'] = ['orders', 'warehouse']
        admission = self.admit()
        lock = contract_lock(admission)
        inventory = {'version': 1, 'operations': {'orders.create': 'orders'}}
        findings = {'version': 1, 'open': []}
        systems = {'orders': {'paths': ['src/orders.py'], 'depends_on': []},
                   'warehouse': {'paths': ['src/warehouse.py'], 'depends_on': []},
                   'media': {'paths': ['src/media.py'], 'depends_on': []}}
        selected, _ = select_affected(admission, inventory, lock, findings, systems, [], ['src/warehouse.py'])
        self.assertEqual(set(selected.operations), {'orders.create'})
        from delivery_assurance_outcome_evidence import complete
        with self.assertRaisesRegex(GateError, 'full approved inventory'):
            complete(selected, 'candidate', {}, ())
        selected, _ = select_affected(admission, inventory, lock, findings, systems, [], ['src/media.py'])
        self.assertEqual(selected.operations, {})
        with self.assertRaisesRegex(GateError, 'no enrolled'):
            compile_outcomes(selected, 'merge')
        with self.assertRaisesRegex(GateError, 'inventory'):
            select_affected(admission, {'version': 1, 'operations': {'other': 'media'}}, lock, findings,
                            systems, [], ['src/media.py'])

    @unittest.skipUnless(__import__('importlib').util.find_spec('pytest'), 'requires native pytest')
    def test_actual_pytest_native_receipts_detect_wrong_semantic_output(self):
        import sys
        from datetime import datetime, timezone
        from delivery_assurance_outcome_evidence import ApprovedInput, PhaseScope, ProtectedFileEvidence, verify_phase
        from delivery_assurance_outcome_native import (ExecutionInputs, run_pytest_case, issue_native_receipt,
                                                       verify_native_capability, CAPABILITY)
        self.catalog['profile'] = 'native-test-profile-v1'
        profile = {'version': 1, 'id': 'native-test-profile-v1', 'phases': ['merge', 'pre-release'],
                   'obligations': {'result': {'kind': 'outcome', 'boundary': 'read', 'capability': CAPABILITY}},
                   'capabilities': {'native-test-v1': [CAPABILITY]}}
        for proof in self.proofs.values():
            proof['requires'] = [CAPABILITY]
            if proof['mode'] == 'positive':
                proof['selector'] += '[correct]'
        scope = PhaseScope('candidate', 'environment', 'merge')
        fingerprint = 'sha256:' + 'a' * 64
        approved = ApprovedInput('protected-fixture', fingerprint, fingerprint, {'orders': 'git:fixture'})
        inputs = ExecutionInputs(scope.candidate, scope.environment, fingerprint, fingerprint, approved.candidate_components)
        for variant, oracle, expected in [('strict', 'order["result"] == "expected"', 'pass'),
                                          ('wrong-accepted', 'order["result"] in ("expected", "wrong")', 'fail')]:
            self.write('tests/test_orders.py', f'''import pytest

def create_order(force_wrong):
    # A successful operation can still deliver an incorrect business result.
    return dict(state="succeeded", order_id="order-1", result="wrong" if force_wrong else "expected")

@pytest.fixture
def order(request):
    actual = create_order(request.param)
    assert (actual["state"], actual["order_id"]) == ("succeeded", "order-1")
    return actual

@pytest.mark.criterion("orders.SC1")
@pytest.mark.parametrize("order", [False, True], ids=["correct", "wrong"], indirect=True)
def test_order(order):
    assert {oracle}
''')
            admission = self.admit(approved_profile=profile)
            store = self.root / variant
            store.mkdir()
            for name in ('merge', 'merge-bad'):
                proof = admission.proofs[name]
                run = run_pytest_case(sys.executable, self.root, proof['selector'], inputs)
                issue_native_receipt(admission, name, scope, approved, run, self.root, store, variant + '-' + name)
            resolver = ProtectedFileEvidence(admission, store, {(scope, name): approved for name in ('merge', 'merge-bad')},
                                              60, lambda: datetime.now(timezone.utc),
                                              capability_validators={CAPABILITY: verify_native_capability})
            self.assertEqual(verify_phase(admission, scope, resolver).status, expected)
            resolver = ProtectedFileEvidence(admission, store, {(scope, name): approved for name in ('merge', 'merge-bad')},
                                              60, lambda: datetime.now(timezone.utc))
            self.assertEqual(verify_phase(admission, scope, resolver).status, 'incomplete')

    def test_affected_paths_must_be_normalized_and_declarations_trigger_all(self):
        from delivery_assurance_outcomes import select_affected, contract_lock
        self.catalog['operations']['orders.create']['anchors'] = ['./src/orders.py']
        with self.assertRaisesRegex(GateError, 'normalized'):
            self.admit()
        self.catalog['operations']['orders.create']['anchors'] = ['src/orders.py']
        for proof in self.proofs.values():
            proof['definition_files'] = ['./tests/test_orders.py']
        with self.assertRaisesRegex(GateError, 'normalized'):
            self.admit()
        for proof in self.proofs.values():
            proof['definition_files'] = ['tests/test_orders.py']
        admission = self.admit()
        systems = {'orders': {'paths': ['src/orders.py'], 'depends_on': []},
                   'config': {'paths': ['contract.json'], 'depends_on': []}}
        selected, reason = select_affected(admission, {'version': 1, 'operations': {'orders.create': 'orders'}},
                                          contract_lock(admission), {'version': 1, 'open': []}, systems, [], ['contract.json'])
        self.assertEqual(set(selected.operations), {'orders.create'})
        self.assertEqual(reason, 'outcome declaration changed')

    def test_exact_native_adapter_refuses_nonsemantic_failure(self):
        from delivery_assurance_outcome_native import exact_outcome
        selector = 'tests/test_orders.py::test_order[wrong]'
        events = [{'selector': selector, 'phase': phase, 'outcome': 'passed', 'assertion_failure': False, 'xfail': False}
                  for phase in ('setup', 'call', 'teardown')]
        events[1].update(outcome='failed', assertion_failure=True)
        def report(exit_code=1):
            return json.dumps({'version': 1, 'events': events, 'exit_code': exit_code}).encode()
        self.assertEqual(exact_outcome(report(), selector, 1), 'fail')
        events[1]['assertion_failure'] = False
        with self.assertRaisesRegex(GateError, 'did not complete'):
            exact_outcome(report(), selector, 1)
        events[0].update(outcome='failed', assertion_failure=True)
        events[1]['assertion_failure'] = True
        with self.assertRaisesRegex(GateError, 'setup/teardown'):
            exact_outcome(report(), selector, 1)
