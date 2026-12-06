"""Owner-local outcome declarations and deterministic evidence bindings.

The caller supplies protected declarations and attested observations. This module
never executes a selector or promotes candidate-owned test output to evidence.
"""

from __future__ import annotations

import argparse
from dataclasses import dataclass, replace
import hashlib
import json
import re
from pathlib import Path
import sys

from delivery_assurance import GateError, STABLE_ID, matches, read_json
from delivery_assurance_criteria import Config, Report, scan, item_name, CLAIM_PREFIX

KINDS = {'outcome', 'invariant', 'identity', 'preservation', 'partial', 'failure', 'recovery'}


def require(condition, message):
    if not condition:
        raise GateError(message)


def mapping(value, required, optional=()):
    require(isinstance(value, dict), 'expected an object')
    require(set(required) <= value.keys() <= set(required) | set(optional),
            f'unknown/missing fields: {sorted(set(required) - value.keys())} / {sorted(value.keys() - set(required) - set(optional))}')
    return value


def ident(value):
    require(matches(STABLE_ID, value), f'invalid stable identifier: {value!r}')
    return value


def prose(value):
    require(isinstance(value, str) and bool(value.strip()), 'expected nonempty text')
    return value


def identifiers(values):
    require(isinstance(values, list) and bool(values), 'expected nonempty identifier list')
    result = tuple(sorted(ident(value) for value in values))
    require(len(set(result)) == len(result), 'duplicate identifier')
    return result


def named(value):
    require(isinstance(value, dict) and bool(value), 'expected nonempty named mapping')
    for key in value:
        ident(key)
    return value


def digest(value, kind):
    payload = json.dumps(value, sort_keys=True, ensure_ascii=False, separators=(',', ':')).encode()
    return 'sha256:' + hashlib.sha256(f'outcome:{kind}:1:1\0'.encode() + payload).hexdigest()


def contained(root, relative):
    require(isinstance(relative, str) and bool(relative), 'invalid relative path')
    path = Path(relative)
    require(not path.is_absolute() and '..' not in path.parts, f'unsafe path {relative!r}')
    resolved = (root / path).resolve()
    require(resolved.is_relative_to(root.resolve()), f'path escapes root: {relative}')
    return resolved


def versioned(data, required, optional=()):
    mapping(data, ('version', *required), optional)
    require(type(data['version']) is int and data['version'] == 1, 'expected integer version 1')
    return data


def read_document(path):
    require(path.is_file() and path.stat().st_size <= 1_000_000, f'missing/oversized document: {path}')
    if path.suffix.lower() in ('.yaml', '.yml'):
        return read_yaml(path)
    result = read_json(path, 'outcome declaration')
    validate_tree(result)
    return result


def validate_tree(value, depth=0):
    require(depth <= 32, 'declaration nesting exceeds 32')
    if isinstance(value, dict):
        require(all(isinstance(key, str) for key in value), 'mapping keys must be strings')
        for item in value.values():
            validate_tree(item, depth + 1)
    elif isinstance(value, list):
        for item in value:
            validate_tree(item, depth + 1)
    else:
        require(type(value) in (str, int, bool, type(None)), 'unsupported declaration scalar')


def read_yaml(path):
    # Import lazily: existing non-outcome commands do not require the YAML parser.
    import yaml

    try:
        source = path.read_text(encoding='utf-8')
        depth = 0
        for event in yaml.parse(source, Loader=yaml.SafeLoader):
            require(not getattr(event, 'anchor', None) and not getattr(event, 'tag', None), 'YAML anchors, aliases and explicit tags are unsupported')
            if isinstance(event, (yaml.MappingStartEvent, yaml.SequenceStartEvent)):
                depth += 1
                require(depth <= 32, 'declaration nesting exceeds 32')
            elif isinstance(event, (yaml.MappingEndEvent, yaml.SequenceEndEvent)):
                depth -= 1
        root = yaml.compose(source, Loader=yaml.SafeLoader)

        def convert(node):
            prefix = 'tag:yaml.org,2002:'
            tag = node.tag.removeprefix(prefix)
            if tag == 'map':
                result = {}
                for key, value in node.value:
                    name = convert(key)
                    require(isinstance(name, str) and name != '<<', 'YAML mapping keys must be strings and not merge keys')
                    require(name not in result, f'duplicate YAML key {name!r}')
                    result[name] = convert(value)
                return result
            if tag == 'seq':
                return [convert(value) for value in node.value]
            if tag == 'str':
                return node.value
            if tag == 'bool' and node.value in ('true', 'false'):
                return node.value == 'true'
            if tag == 'null' and node.value == 'null':
                return None
            if tag == 'int' and str(int(node.value)) == node.value:
                return int(node.value)
            raise GateError(f'unsupported or ambiguous YAML scalar: {node.value!r}')

        require(root is not None, 'empty YAML document')
        result = convert(root)
        validate_tree(result)
        return result
    except (yaml.YAMLError, ValueError, RecursionError) as error:
        raise GateError(f'invalid YAML declaration {path}: {error}') from error


@dataclass(frozen=True)
class Admission:
    operations: dict
    proofs: dict
    missing_selectors: tuple[str, ...]
    definition_digests: dict
    criterion_digests: dict
    phases: tuple[str, ...]
    profile_digest: str
    anchors: dict[str, tuple[str, ...]]
    proof_inputs: dict[str, dict[str, str]]
    declaration_paths: tuple[str, ...]
    full_inventory: bool = True


PILOT_PROFILE = 'deterministic-pilot-v1'


def profile_definition(raw):
    """Normalize an independently approved profile, not a candidate-selected module."""
    versioned(raw, ('id', 'phases', 'obligations', 'capabilities'), ('completion_required',))
    require(type(raw.get('completion_required', False)) is bool, 'invalid completion requirement')
    ident(raw['id'])
    phases = identifiers(raw['phases'])
    require(isinstance(raw['obligations'], dict), 'invalid profile obligations')
    obligations = {}
    for name, obligation in raw['obligations'].items():
        ident(name)
        mapping(obligation, (), ('kind', 'boundary', 'capability', 'scenario'))
        require(bool(obligation), f'{name}: empty obligation')
        for value in obligation.values():
            ident(value)
        require('kind' not in obligation or obligation['kind'] in KINDS, f'{name}: unknown clause kind')
        obligations[name] = obligation
    require(isinstance(raw['capabilities'], dict), 'invalid profile capabilities')
    capabilities = {ident(adapter): identifiers(values) for adapter, values in raw['capabilities'].items()}
    require({row['capability'] for row in obligations.values() if 'capability' in row} <=
            {cap for values in capabilities.values() for cap in values}, 'unregistered profile capability')
    result = {'version': 1, 'id': raw['id'], 'phases': phases, 'obligations': obligations, 'capabilities': capabilities}
    if 'completion_required' in raw:
        result['completion_required'] = raw['completion_required']
    return result


def validate_obligations(contract, profile, proofs):
    dispositions = {}
    raw = contract.get('dispositions', [])
    require(isinstance(raw, list), 'invalid dispositions')
    for row in raw:
        mapping(row, ('obligation', 'status', 'reason'), ('approval',))
        key = ident(row['obligation'])
        require(key in profile['obligations'] and key not in dispositions, 'unknown/duplicate disposition')
        prose(row['reason'])
        require(row['status'] in ('not_applicable', 'unresolved'), 'invalid disposition status')
        require(row['status'] != 'unresolved', f'{key}: unresolved obligation')
        prose(row.get('approval'))
        dispositions[key] = row
    for key, obligation in profile['obligations'].items():
        qualifying = []
        for clause in contract['clauses']:
            if any(clause[field] != obligation[field] for field in ('kind', 'scenario') if field in obligation):
                continue
            names = {item['proof'] for phase in clause['proofs'].values() for item in phase}
            names.update(item['proof'] for item in clause['negative'])
            if 'boundary' in obligation and (obligation['boundary'] not in contract['boundaries'] or
                    not all(obligation['boundary'] in proofs[name]['observes'] for name in names)):
                continue
            if 'capability' in obligation and not all(obligation['capability'] in proofs[name].get('requires', ()) for name in names):
                continue
            qualifying.append(clause)
        require(bool(qualifying) != (key in dispositions), f'{contract["operation"]}: missing or contradictory profile obligation {key}')
    return sorted(raw, key=lambda row: row['obligation'])


def proof_definition(value, profile):
    required = ('adapter', 'selector', 'scenario', 'mode', 'decision', 'criteria', 'assertions',
                'observes', 'dependencies', 'definition_files', 'fixtures', 'resource_profile')
    mapping(value, required, ('control', 'requires'))
    result = dict(value)
    for key in ('adapter', 'scenario', 'decision', 'resource_profile'):
        ident(value[key])
    prose(value['selector'])
    for key in ('criteria', 'assertions', 'observes', 'dependencies', 'fixtures'):
        result[key] = identifiers(value[key])
    from delivery_assurance_systems import prefixes
    require(isinstance(value['definition_files'], list) and value['definition_files'], 'missing proof definition files')
    prefixes(value['definition_files'], 'proof definition files')
    require(len(set(value['definition_files'])) == len(value['definition_files']), 'duplicate definition file')
    result['definition_files'] = sorted(value['definition_files'])
    if 'requires' in value:
        result['requires'] = identifiers(value['requires'])
        require(set(result['requires']) <= set(profile['capabilities'].get(value['adapter'], ())), 'unregistered evidence capability')
    require(value['mode'] in ('positive', 'negative-control'), 'unknown proof mode')
    if value['mode'] == 'negative-control':
        control = mapping(value.get('control'), ('against', 'perturbation'))
        ident(control['against']); prose(control['perturbation'])
    else:
        require('control' not in value, 'positive proof cannot declare a control')
    return result


def binding(raw, negative=False):
    fields = ('proof', 'assertion', 'against') if negative else ('proof', 'assertion')
    mapping(raw, fields)
    return tuple(ident(raw[key]) for key in fields)


def proof_link(proof, assertion, clause, proofs, decision, mode):
    require(proof in proofs, f'unknown proof {proof}')
    definition = proofs[proof]
    require(definition['mode'] == mode and definition['decision'] == decision, f'{proof}: wrong mode/decision')
    require(assertion in definition['assertions'], f'{proof}: unknown assertion {assertion}')
    require(set(clause['criteria']) <= set(definition['criteria']), f'{proof}: missing criterion links')
    return definition


ASYNC_ROLES = ('admission', 'queue', 'dispatch', 'provider', 'publication', 'read')


def async_boundaries(roles, contract):
    roles = mapping(roles, ASYNC_ROLES)
    boundaries = {}
    for role, value in roles.items():
        if isinstance(value, dict):
            mapping(value, ('not_applicable',))
            prose(value['not_applicable'])
            require(role not in ('admission', 'dispatch'), f'{role}: required async boundary')
        else:
            require(ident(value) in contract['boundaries'], f'{role}: unknown async boundary')
            boundaries[role] = value
    return boundaries


def validate_lifecycle(lifecycle, boundaries):
    lifecycle = mapping(lifecycle, ('initial', 'states', 'transitions'))
    states = named(lifecycle['states'])
    for description in states.values():
        prose(description)
    require(ident(lifecycle['initial']) in states, 'unknown initial state')
    require(isinstance(lifecycle['transitions'], list) and lifecycle['transitions'], 'missing async transitions')
    transitions = set()
    successors = {state: set() for state in states}
    for transition in lifecycle['transitions']:
        mapping(transition, ('from', 'to', 'role', 'condition'))
        source, target, role = (ident(transition[key]) for key in ('from', 'to', 'role'))
        require(source in states and target in states and role in boundaries, 'unknown transition state or role')
        prose(transition['condition'])
        require((source, target, role) not in transitions, 'duplicate async transition')
        transitions.add((source, target, role))
        successors[source].add(target)
    reached = {lifecycle['initial']}
    pending = [lifecycle['initial']]
    while pending:
        targets = successors[pending.pop()] - reached
        reached.update(targets)
        pending.extend(targets)
    require(reached == states.keys(), 'unreachable async lifecycle state')


def validate_witness(witness):
    witness = mapping(witness, ('type', 'identity', 'metadata'))
    prose(witness['type'])
    identity = named(witness['identity'])
    require(isinstance(witness['metadata'], dict), 'invalid witness metadata')
    require(not identity.keys() & witness['metadata'].keys(), 'witness identity overlaps metadata')
    for field, definition in (*identity.items(), *witness['metadata'].items()):
        ident(field)
        mapping(definition, ('type', 'meaning'))
        prose(definition['type']); prose(definition['meaning'])


def validate_actual_use(raw, boundaries):
    actual_use = mapping(raw['actual_use'], ('roles', 'condition'))
    uses = identifiers(actual_use['roles'])
    require(set(uses) <= boundaries.keys() and 'dispatch' in uses, 'missing actual-use dispatch validation')
    require('provider' not in boundaries or 'provider' in uses, 'missing actual-use provider validation')
    prose(actual_use['condition'])
    publication = raw['publication']
    if 'publication' in boundaries:
        mapping(publication, ('condition', 'transaction'))
        prose(publication['condition']); prose(publication['transaction'])
        require('publication' in uses, 'missing actual-use publication validation')
    else:
        mapping(publication, ('not_applicable',))
        prose(publication['not_applicable'])
    prose(raw['resolver'])


def validate_interleavings(raw, boundaries, clauses, proofs):
    claimed_selectors = {}

    def race_clause(clause_id, roles, kinds):
        require(ident(clause_id) in clauses, 'unknown race/replay clause')
        clause = clauses[clause_id]
        require(clause['kind'] in kinds, 'race/replay clause must assert an invariant or recovery')
        for rows in (*clause['proofs'].values(), clause['negative']):
            for binding_row in rows:
                proof = proofs[binding_row['proof']]
                require({boundaries[role] for role in roles} <= set(proof['observes']),
                        f'{clause_id}: proof misses actual interleaving boundary')
                require('native-test-result-v1' in proof.get('requires', ()),
                        f'{clause_id}: race/replay proof lacks verified native test capability')
                selector = (proof['decision'], proof['adapter'], proof['selector'])
                require(claimed_selectors.setdefault(selector, clause_id) == clause_id,
                        'interleavings and replay require independent native selectors')
        return clause

    require(isinstance(raw['interleavings'], list) and raw['interleavings'], 'missing deterministic interleavings')
    covered_roles, race_ids, race_clauses = set(), set(), set()
    for race in raw['interleavings']:
        mapping(race, ('id', 'pause', 'mutate', 'resume', 'persistence', 'clause'))
        key = ident(race['id'])
        require(key not in race_ids, 'duplicate interleaving')
        race_ids.add(key)
        pause, resume = ident(race['pause']), ident(race['resume'])
        require(pause in boundaries and resume in boundaries and pause != resume, 'invalid interleaving endpoints')
        prose(race['mutate']); prose(race['persistence'])
        clause_id = race['clause']
        require(ident(clause_id) not in race_clauses, 'interleavings must bind independent assertion clauses')
        race_clauses.add(clause_id)
        race_clause(clause_id, (pause, resume), {'invariant', 'identity', 'preservation'})
        covered_roles.update((pause, resume))
    require(set(boundaries) <= covered_roles, 'missing deterministic interleaving coverage for async roles')
    recovery = mapping(raw['recovery'], ('idempotency', 'replay_clause'))
    prose(recovery['idempotency'])
    race_clause(recovery['replay_clause'], ('dispatch',), {'recovery'})


def concurrency_definition(raw, contract, clauses, proofs):
    """Validate protected lifecycle, witness and native race/replay proof bindings.

    The declaration is not runtime evidence. The existing native receipt verifier
    must observe the approved assertion and its deliberately failing control.
    """
    mapping(raw, ('lifecycle', 'witness', 'roles', 'actual_use', 'publication',
                  'resolver', 'interleavings', 'recovery'))
    boundaries = async_boundaries(raw['roles'], contract)
    validate_lifecycle(raw['lifecycle'], boundaries)
    validate_witness(raw['witness'])
    validate_actual_use(raw, boundaries)
    validate_interleavings(raw, boundaries, clauses, proofs)
    return raw


COMPLETION_KINDS = {'outcome': 'outcome', 'partial': 'partial', 'failure': 'failure',
                    'recovery': 'recovery', 'preservation': 'preservation',
                    'cancelled': 'failure', 'superseded': 'failure'}


def completion_symbol(value):
    """A root-relative source reference resolved by the controller's language adapter."""
    prose(value)
    path, separator, symbol = value.partition('#')
    require(separator and re.fullmatch(r'[A-Za-z_][A-Za-z0-9_.]*', symbol)
            and not any(part in ('', '.', '..') for part in path.split('/'))
            and '\\' not in path and ':' not in path, 'invalid completion symbol reference')
    return value


def completion_definition(raw, contract, clauses, proofs):
    versioned(raw, ('terminal',))
    terminal = mapping(raw['terminal'], ('success', 'incomplete', 'predicate', 'publisher',
                                         'witness', 'boundary', 'writes', 'clauses'))
    result = dict(terminal)
    for key in ('success', 'incomplete', 'writes'):
        refs = terminal[key]
        require(isinstance(refs, list) and refs, f'completion {key} requires explicit symbols')
        normalized = sorted(completion_symbol(ref) for ref in refs)
        require(len(normalized) == len(set(normalized)), f'duplicate completion {key} symbol')
        result[key] = normalized
    for key in ('predicate', 'publisher', 'witness'):
        completion_symbol(terminal[key])
    require(not set(result['success']) & set(result['incomplete']), 'overlapping success and incomplete boundary')
    symbols = [*result['success'], *result['incomplete'], *result['writes'], result['predicate'], result['publisher'], result['witness']]
    require(len(set(symbols)) == len(symbols), 'completion roles must be distinct')
    boundary = ident(terminal['boundary'])
    require(boundary in contract['boundaries'], 'unknown completion observation boundary')
    mapping(terminal['clauses'], COMPLETION_KINDS)
    require(len(set(terminal['clauses'].values())) == len(COMPLETION_KINDS), 'completion terminal states require distinct clauses')
    for role, clause_id in terminal['clauses'].items():
        require(ident(clause_id) in clauses and clauses[clause_id]['kind'] == COMPLETION_KINDS[role],
                f'completion requires {role} clause')
        clause = clauses[clause_id]
        for rows in (*clause['proofs'].values(), clause['negative']):
            for row in rows:
                proof = proofs[row['proof']]
                require(boundary in proof['observes'], 'completion proof misses terminal boundary')
                require('native-test-result-v1' in proof.get('requires', ()), 'completion proof lacks verified native test capability')
        for row in clause['negative']:
            positive, control = proofs[row['against']], proofs[row['proof']]
            require(positive['adapter'] == control['adapter']
                    and positive['selector'].partition('[')[0] == control['selector'].partition('[')[0],
                    'completion control must exercise same native oracle')
    return {'version': 1, 'terminal': result}


def completion_bindings(admission):
    """Exact normalized bindings for source adapters; not verification evidence."""
    return {operation: {'terminal': contract['enforcement']['terminal'],
                        'definition': digest(contract['enforcement'], 'completion-binding')}
            for operation, contract in sorted(admission.operations.items()) if 'enforcement' in contract}


def contract_definition(raw, operation, owner, phases, proofs, report, profile, contract_path=None):
    versioned(raw, ('operation', 'owner', 'entrypoint', 'significance', 'boundaries', 'effects', 'scenarios', 'clauses'), ('dispositions', 'concurrency', 'resources', 'enforcement'))
    require(raw['operation'] == operation and raw['owner'] == owner, f'{operation}: catalog identity mismatch')
    prose(raw['entrypoint']); identifiers(raw['significance'])
    for field in ('boundaries', 'effects'):
        for description in named(raw[field]).values():
            prose(description)
    scenarios = named(raw['scenarios'])
    for scenario in scenarios.values():
        mapping(scenario, ('context', 'effects'))
        prose(scenario['context'])
        require(set(identifiers(scenario['effects'])) <= raw['effects'].keys(), 'unknown scenario effect')
    require(isinstance(raw['clauses'], list) and raw['clauses'], 'missing clauses')
    clauses = {}
    covered = set()
    for clause in raw['clauses']:
        mapping(clause, ('id', 'kind', 'scenario', 'effects', 'expect', 'criteria', 'proofs', 'negative'))
        key = ident(clause['id'])
        require(key not in clauses, f'duplicate clause {key}')
        require(clause['kind'] in KINDS, f'{key}: unknown clause kind')
        scenario = ident(clause['scenario'])
        require(scenario in scenarios, f'{key}: unknown scenario')
        effects = identifiers(clause['effects'])
        require(set(effects) <= set(scenarios[scenario]['effects']), f'{key}: unknown effect')
        covered.update((scenario, effect) for effect in effects)
        prose(clause['expect'])
        for criterion in identifiers(clause['criteria']):
            existing = report.criteria.get(criterion)
            require(existing is not None and existing.pending is None and existing.decision is None,
                    f'{key}: criterion {criterion} not active')
        require(isinstance(clause['proofs'], dict) and set(clause['proofs']) == set(phases), f'{key}: missing/unknown phase')
        positive = set()
        for phase, bindings in clause['proofs'].items():
            require(isinstance(bindings, list) and bindings, f'{key}: empty proof phase')
            phase_pairs = [binding(item) for item in bindings]
            require(len(set(phase_pairs)) == len(phase_pairs), f'{key}: duplicate proof binding')
            for proof, assertion in phase_pairs:
                definition = proof_link(proof, assertion, clause, proofs, phase, 'positive')
                require(definition['scenario'] == scenario, f'{proof}: mismatched scenario')
                require(set(definition['observes']) <= raw['boundaries'].keys(), f'{proof}: unknown boundary')
                positive.add((proof, assertion))
        require(isinstance(clause['negative'], list) and clause['negative'], f'{key}: missing negative control')
        qualified = set()
        for item in clause['negative']:
            proof, assertion, against = binding(item, True)
            require((against, assertion) in positive, f'{proof}: missing paired positive')
            paired = proofs[against]
            definition = proof_link(proof, assertion, clause, proofs, paired['decision'], 'negative-control')
            require(definition['control']['against'] == against and definition['scenario'] != paired['scenario'], f'{proof}: invalid counterexample')
            require(definition['observes'] == paired['observes'], f'{proof}: mismatched control boundaries')
            require(definition.get('requires', ()) == paired.get('requires', ()), f'{proof}: mismatched control capabilities')
            qualified.add((against, assertion))
        require(qualified == positive, f'{key}: unqualified positive assertion')
        clauses[key] = clause
    require(any(c['kind'] == 'outcome' for c in clauses.values()), f'{operation}: no business outcome')
    require(all((s, e) in covered for s, sc in scenarios.items() for e in sc['effects']), f'{operation}: uncovered scenario/effect')
    result = dict(raw)
    require(not profile.get('completion_required') or 'enforcement' in raw,
            f'{operation}: business completion enforcement required')
    if 'enforcement' in raw:
        result['enforcement'] = completion_definition(raw['enforcement'], raw, clauses, proofs)
    require('asynchronous' not in raw['significance'] or 'concurrency' in raw,
            f'{operation}: significant asynchronous operation lacks concurrency invariants')
    if 'concurrency' in raw:
        result['concurrency'] = concurrency_definition(raw['concurrency'], raw, clauses, proofs)
    require(('resource-intensive' in raw['significance']) == ('resources' in raw),
            f'{operation}: resource-intensive classification requires a resource contract')
    if 'resources' in raw:
        from delivery_assurance_outcome_resources import resource_definition
        result['resources'] = resource_definition(raw['resources'], raw, clauses, proofs, contract_path)
    if 'dispositions' in raw:
        result['dispositions'] = validate_obligations(raw, profile, proofs)
    else:
        validate_obligations(raw, profile, proofs)
    result['significance'] = identifiers(raw['significance'])
    result['scenarios'] = {key: {**value, 'effects': identifiers(value['effects'])} for key, value in scenarios.items()}
    result['clauses'] = [dict(clause, effects=identifiers(clause['effects']), criteria=identifiers(clause['criteria']),
                              proofs={key: sorted(value, key=lambda row: (row['proof'], row['assertion'])) for key, value in clause['proofs'].items()},
                              negative=sorted(clause['negative'], key=lambda row: (row['proof'], row['assertion'], row['against'])))
                         for clause in sorted(clauses.values(), key=lambda row: row['id'])]
    return result


def load_catalog(path, root, report: Report, phases=('merge', 'pre-release'), planning=False, *, approved_profile=None):
    catalog = versioned(read_document(path), ('profile', 'operations', 'proof_registries', 'exclusions'))
    profile = profile_definition(approved_profile if approved_profile is not None else {
        'version': 1, 'id': PILOT_PROFILE, 'phases': list(phases), 'obligations': {}, 'capabilities': {}})
    require(catalog['profile'] == profile['id'], 'unapproved/unsupported profile')
    phases = profile['phases']
    require(catalog['exclusions'] == [], 'exclusions require protected approval integration')
    from delivery_assurance_systems import prefixes
    proofs = {}
    declarations = [path.resolve()]
    require(isinstance(catalog['proof_registries'], list) and catalog['proof_registries'], 'missing proof registries')
    for location in catalog['proof_registries']:
        registry_path = contained(path.parent, location)
        declarations.append(registry_path)
        registry = versioned(read_document(registry_path), ('proofs',))
        for key, value in named(registry['proofs']).items():
            require(key not in proofs, f'duplicate proof {key}')
            proofs[key] = proof_definition(value, profile)
    missing = []
    fingerprints = {}
    proof_inputs = {}
    for key, definition in proofs.items():
        selector = definition['selector']
        inputs = {}
        for file in definition['definition_files']:
            target = contained(root, file)
            if not target.is_file():
                missing.append(f'{key}: {file}')
            else:
                inputs[file] = hashlib.sha256(target.read_bytes()).hexdigest()
        checks = {}
        for criterion in definition['criteria']:
            native = any(link.test == selector.split('[', 1)[0] for link in report.tests_for(criterion))
            declared = [check for check in report.checks_for(criterion) if check.id == selector]
            if native:
                require(selector.split('::', 1)[0] in definition['definition_files'], f'{key}: selector file not declared as proof input')
            for check in declared:
                checks[check.id] = check.declaration()
            if not native and not declared:
                missing.append(f'{key}: {criterion}: {selector}')
        proof_inputs[key] = inputs
        fingerprints[key] = digest({'declaration': definition, 'inputs': inputs, 'checks': checks}, 'proof')
    require(planning or not missing, f'unresolved native definitions: {missing}')
    operations = {}
    anchors = {}
    for operation, entry in named(catalog['operations']).items():
        mapping(entry, ('system', 'contract', 'anchors'))
        owner = ident(entry['system'])
        require(isinstance(entry['anchors'], list) and entry['anchors'], f'{operation}: missing anchors')
        prefixes(entry['anchors'], f'{operation} anchors')
        for anchor in entry['anchors']:
            contained(root, anchor)
        require(len(set(entry['anchors'])) == len(entry['anchors']), 'duplicate operation anchor')
        anchors[operation] = tuple(sorted(entry['anchors']))
        contract_path = contained(path.parent, entry['contract'])
        declarations.append(contract_path)
        raw = read_document(contract_path)
        operations[operation] = contract_definition(raw, operation, owner, phases, proofs, report, profile,
                                                    contract_path.relative_to(root.resolve()).as_posix()
                                                    if contract_path.is_relative_to(root.resolve()) else None)
    return Admission(operations, proofs, tuple(sorted(missing)), fingerprints, {key: value.digest for key, value in report.criteria.items()}, tuple(phases), digest(profile, 'profile'), anchors, proof_inputs,
                     tuple(sorted({path.relative_to(root.resolve()).as_posix() for path in declarations if path.is_relative_to(root.resolve())})))



def contract_lock(admission):
    """Deterministic meanings for protected review; generating this grants no approval."""
    return {'version': 1, 'profile': admission.profile_digest, 'anchors': {key: list(value) for key, value in admission.anchors.items()}, 'operations': {key: digest(value, 'contract') for key, value in sorted(admission.operations.items())},
            'proofs': dict(sorted(admission.definition_digests.items())),
            'criteria': {key: admission.criterion_digests[key] for key in sorted({criterion for operation in admission.operations.values() for clause in operation['clauses'] for criterion in clause['criteria']})}}


def admit(admission, inventory, approved_lock, findings):
    """Check protected pilot inventory, approved definitions and current open findings.

    Scope of this pilot is the full inventory; exclusions, partial selection and
    additional capabilities require a future protected profile implementation.
    """
    require(admission.full_inventory, 'full approved inventory required for admission')
    versioned(inventory, ('operations',), ('asynchronous_operations', 'resource_intensive_operations', 'cancellable_resource_operations'))
    operations = named(inventory['operations'])
    require(set(operations) == set(admission.operations), 'inventory and active contracts differ')
    for name, owner in operations.items():
        require(owner == admission.operations[name]['owner'], f'{name}: inventory owner mismatch')
    declared = inventory.get('asynchronous_operations', [])
    require(isinstance(declared, list), 'invalid protected async inventory')
    asynchronous = {name for name, contract in admission.operations.items()
                    if 'asynchronous' in contract['significance'] or 'concurrency' in contract}
    approved_async = {ident(name) for name in declared}
    require(len(approved_async) == len(declared) and approved_async == asynchronous,
            'protected asynchronous inventory and contracts differ')
    from delivery_assurance_outcome_resources import validate_resource_inventory
    validate_resource_inventory(admission.operations, inventory)
    require(not admission.missing_selectors, 'unresolved native definitions')
    require(approved_lock == contract_lock(admission), 'definitions differ from approved lock')
    versioned(findings, ('open',), ('completion',))
    require(findings['open'] == [], 'open semantic findings block admission')
    expected_completion = {operation: row['definition'] for operation, row in completion_bindings(admission).items()}
    require(findings.get('completion', {}) == expected_completion,
            'missing or stale completion boundary findings')
    return admission


def select_affected(admission, inventory, approved_lock, findings, systems, globals_, changes):
    """Select from fully admitted inventory using the existing system-impact owner.

    Direct operation anchors and declared proof dependencies/definition inputs can
    broaden, never narrow, the system plan's transitive selection.
    """
    from delivery_assurance_systems import affected

    admit(admission, inventory, approved_lock, findings)
    require({contract['owner'] for contract in admission.operations.values()} <= systems.keys(), 'unknown operation owner in system plan')
    selected, reason = affected(systems, globals_, changes)
    owners = set(selected)
    if set(changes) & set(admission.declaration_paths):
        owners = set(systems)
        reason = 'outcome declaration changed'
    def touches(path, prefix):
        return path == prefix or path.startswith(prefix + '/')
    operations = {}
    for name, contract in admission.operations.items():
        references = {row['proof'] for clause in contract['clauses'] for phase in clause['proofs'].values() for row in phase}
        references.update(row['proof'] for clause in contract['clauses'] for row in clause['negative'])
        dependencies = {owner for ref in references for owner in admission.proofs[ref]['dependencies']}
        require(dependencies <= systems.keys(), f'{name}: unknown proof dependency system')
        paths = (*admission.anchors[name], *(path for ref in references for path in admission.proofs[ref]['definition_files']))
        if contract['owner'] in owners or dependencies & owners or any(touches(change, path) for path in paths for change in changes):
            operations[name] = contract
    # Empty selection is not a verified outcome. The caller can separately decide
    # whether its ordinary system gate has any enrolled operations to evaluate.
    return replace(admission, operations=operations, anchors={key: admission.anchors[key] for key in operations},
                   full_inventory=False), reason


def plan_jobs(admission: Admission, phase, candidate, environment):
    require(not admission.missing_selectors, 'unresolved native definitions')
    require(phase in admission.phases, f'unknown phase {phase}')
    prose(candidate); prose(environment)
    jobs = {}
    for contract in admission.operations.values():
        for clause in contract['clauses']:
            for item in clause['proofs'][phase]:
                jobs[item['proof']] = admission.proofs[item['proof']]
            for item in clause['negative']:
                proof = admission.proofs[item['proof']]
                if proof['decision'] == phase:
                    jobs[item['proof']] = proof
    return {'version': 1, 'candidate': candidate, 'environment': environment, 'decision': phase,
            'jobs': {key: {'definition': admission.definition_digests[key], **value} for key, value in sorted(jobs.items())}}




@dataclass(frozen=True)
class CompiledLeaf:
    id: str
    owner: str
    operation: str
    clause: str
    decision: str
    fingerprint: str
    criterion_claims: tuple[str, ...]


def compile_outcomes(admission, decision):
    """Build a deterministic graph delta; the protected controller owns publication."""
    require(not admission.missing_selectors, 'unresolved native definitions')
    require(decision in admission.phases, 'unknown decision')
    require(bool(admission.operations), 'no enrolled operations selected')
    leaves = []
    for operation, contract in sorted(admission.operations.items()):
        for clause in sorted(contract['clauses'], key=lambda row: row['id']):
            key = [operation, clause['id'], decision]
            stem = re.sub(r'[^A-Z0-9]+', '_', '-'.join(key).upper())[:120]
            leaf_id = f"OUTEVAL-{stem}-{digest(key, 'leaf-id')[-16:].upper()}"
            controls = [item for item in clause['negative'] if admission.proofs[item['proof']]['decision'] == decision]
            references = sorted({item['proof'] for item in clause['proofs'][decision] + controls})
            fingerprint = digest({'key': key, 'contract': contract, 'proofs': {proof: admission.definition_digests[proof] for proof in references},
                                  'criteria': {criterion: admission.criterion_digests[criterion] for criterion in clause['criteria']},
                                  'profile': admission.profile_digest}, 'leaf')
            leaves.append(CompiledLeaf(leaf_id, contract['owner'], operation, clause['id'], decision, fingerprint,
                                       tuple(item_name(CLAIM_PREFIX, criterion) for criterion in sorted(clause['criteria']))))
    require(len({leaf.id for leaf in leaves}) == len(leaves), 'outcome leaf ID collision')
    return tuple(leaves)



def graph_preview(admission, decision):
    """Render owner-scoped TSF leaves and link declarations for protected authoring."""
    leaves = compile_outcomes(admission, decision)
    result = {}
    for leaf in leaves:
        clause = next(row for row in admission.operations[leaf.operation]['clauses'] if row['id'] == leaf.clause)
        configuration = {'id': leaf.id, 'operation': leaf.operation, 'clause': leaf.clause,
                         'decision': leaf.decision, 'fingerprint': leaf.fingerprint}
        text = ('---\nnormative: true\ngenerated-by: delivery-assurance outcomes\n'
                'evidence:\n    type: outcome_evidence\n    configuration:\n' +
                ''.join(f'        {key}: {json.dumps(value)}\n' for key, value in configuration.items()) +
                '---\n\n' + clause['expect'] + '\n')
        result[leaf.id] = {'owner': leaf.owner, 'item': text, 'parents': leaf.criterion_claims,
                           'fingerprint': leaf.fingerprint}
    return result



def check_graph(admission, owner, workspace, policy, decision):
    """Fail closed when the protected workspace and decision differ from the compiler."""
    desired = {key: value for key, value in graph_preview(admission, decision).items() if value['owner'] == owner}
    require(bool(desired), f'no outcome leaves for owner {owner}')
    versioned(policy, ('decisions',))
    entries = policy['decisions'].get(decision, {})
    actual = {key: value for key, value in entries.items() if key.startswith('OUTEVAL-')}
    require(actual == {key: value['fingerprint'] for key, value in desired.items()}, 'stale/missing/extra outcome policy entries')
    phase_line = f'        decision: {json.dumps(decision)}'
    for path in workspace.glob('OUTEVAL-*.md'):
        if path.stem in desired:
            continue
        text = path.read_text(encoding='utf-8')
        require('generated-by: delivery-assurance outcomes' in text, f'{path.name}: reserved outcome item prefix')
        if phase_line in text.splitlines():
            require(path.stem in desired, f'{path.name}: stale outcome graph item')
    for key, value in desired.items():
        path = workspace / f'{key}.md'
        require(path.is_file() and path.read_text(encoding='utf-8') == value['item'], f'{key}: stale/missing generated TSF item')
        for claim in value['parents']:
            require((workspace / f'{claim}.md').is_file(), f'{key}: missing local criterion parent {claim}')
    return tuple(sorted(desired))


def publish_graph(admission, inventory, approved_lock, findings, owner, workspace, policy_path, decision,
                  *, trudag='trudag', timeout=60):
    """Reconcile a protected staging workspace using native TruDag commands.

    The controller must supply a reviewed snapshot and a staging worktree; this
    does not commit, push, approve changed policy fingerprints or retire leaves.
    A failed command leaves the staging worktree unqualified for inspection.
    """
    import subprocess

    admit(admission, inventory, approved_lock, findings)
    require(type(timeout) is int and timeout > 0, 'invalid publication timeout')
    require(workspace.is_dir(), 'missing protected graph workspace')
    original = read_document(policy_path)
    leaves = tuple(leaf for leaf in compile_outcomes(admission, decision) if leaf.owner == owner)
    require(bool(leaves), f'no outcome leaves for owner {owner}')
    desired = {key: value for key, value in graph_preview(admission, decision).items() if value['owner'] == owner}
    policy = policy_delta(original, leaves, decision)

    def native(*args):
        try:
            proc = subprocess.run([trudag, 'manage', *args], cwd=workspace, capture_output=True, text=True,
                                  timeout=timeout, check=False)
        except (OSError, subprocess.TimeoutExpired) as error:
            raise GateError(f'TruDag command failed: {args[0]}') from error
        require(proc.returncode == 0, f'TruDag {args[0]} failed: {proc.stderr.strip()}')
        return proc.stdout.strip()

    for key, item in desired.items():
        path = workspace / f'{key}.md'
        if path.exists():
            require(path.is_file() and path.read_text(encoding='utf-8') == item['item'],
                    f'{key}: existing graph item differs; use reviewed graph replacement')
        for parent in item['parents']:
            require((workspace / f'{parent}.md').is_file(), f'{key}: missing local criterion {parent}')
    # Preflight all inputs before any write. New generated items only; retirement
    # and changing existing graph definitions remain protected review operations.
    for key, item in desired.items():
        path = workspace / f'{key}.md'
        if not path.exists():
            with path.open('x', encoding='utf-8') as output:
                output.write(item['item'])
            native('add-item', path.name)
            native('set-item', key)
        else:
            # Ensure file alone has not been substituted for a registered item.
            native('show-item', key)
        for parent in item['parents']:
            status = native('show-link', parent, key)
            if status.endswith('=> UNLINKED'):
                native('create-link', parent, key)
                status = native('show-link', parent, key)
            require(status.endswith('=> LINKED'), f'{parent}/{key}: link not reviewed')
    native('lint', '--fail-on-error')
    check_graph(admission, owner, workspace, policy, decision)
    # Policy is published only after successful native graph reconciliation.
    if policy != original:
        import tempfile
        with tempfile.NamedTemporaryFile('w', dir=policy_path.parent, encoding='utf-8', delete=False) as output:
            output.write(json.dumps(policy, sort_keys=True, indent=2) + '\n')
            staged = Path(output.name)
        staged.replace(policy_path)
    return tuple(sorted(desired))


def policy_delta(policy, leaves, decision):
    """Add this graph's admitted leaf IDs without replacing any existing evaluations.

    Removal/retirement requires a protected baseline and is not supported here.
    """
    versioned(policy, ('decisions',))
    require(isinstance(policy['decisions'], dict), 'invalid policy decisions')
    result = json.loads(json.dumps(policy))
    entries = result['decisions'].setdefault(decision, {})
    require(isinstance(entries, dict), 'invalid policy decision')
    desired = {leaf.id: leaf.fingerprint for leaf in leaves if leaf.decision == decision}
    existing = {key for key in entries if key.startswith('OUTEVAL-')}
    require(existing <= desired.keys(), 'outcome retirement requires protected approval')
    # A mismatch is intentionally not overwritten: controller must approve a new snapshot.
    require(all(entries[key] == desired[key] for key in existing), 'outcome definition differs from protected policy')
    entries.update(desired)
    return result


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


def evaluate_clause(admission, operation, clause_id, phase, candidate, environment, observations):
    """Evaluate attested observations; authentication belongs to the protected caller.

    Missing/stale observations are not contradiction. Preserve verified contradictions
    independently of incomplete sibling evidence. Negative controls must observe the
    same assertion implementation as their exact positive pair.
    """
    contract = admission.operations[operation]
    clause = next(c for c in contract['clauses'] if c['id'] == clause_id)
    positives = [binding(item) for item in clause['proofs'][phase]]
    controls = [binding(item, True) for item in clause['negative'] if admission.proofs[item['proof']]['decision'] == phase]
    incomplete, contradictions, evidence = [], [], []
    if admission.missing_selectors:
        incomplete.append('unresolved native definitions')
    indexed = {}
    for observed in observations:
        indexed.setdefault((observed.proof, observed.assertion), []).append(observed)

    def verified(proof, assertion):
        rows = indexed.get((proof, assertion), [])
        label = f'{proof}/{assertion}'
        if len(rows) != 1:
            incomplete.append(f'{label}: missing/duplicate observation')
            return None
        row = rows[0]
        expected = admission.proofs[proof]
        if (row.definition != admission.definition_digests[proof] or row.candidate != candidate or
                row.environment != environment or row.phase != phase or row.execution != 'completed' or
                set(row.boundaries) != set(expected['observes']) or
                set(row.capabilities) != set(expected.get('requires', ())) or not row.assertion_definition or not row.evidence or
                row.outcome not in ('pass', 'fail')):
            incomplete.append(f'{label}: incomplete/mismatched observation')
            return None
        evidence.append(row.evidence)
        return row

    valid = {}
    for proof, assertion in positives:
        row = verified(proof, assertion)
        if row is not None:
            valid[(proof, assertion)] = row
            if row.outcome == 'fail':
                contradictions.append(f'{proof}/{assertion}: positive rejected')
    for proof, assertion, against in controls:
        row = verified(proof, assertion)
        paired = valid.get((against, assertion))
        if row is not None:
            if paired is None or row.assertion_definition != paired.assertion_definition:
                incomplete.append(f'{proof}/{assertion}: unmatched assertion definition')
            elif row.outcome == 'pass':
                contradictions.append(f'{proof}/{assertion}: accepted counterexample')
    status = 'fail' if contradictions else 'incomplete' if incomplete else 'pass'
    return ClauseReport(operation, clause_id, status, tuple(contradictions), tuple(incomplete), tuple(sorted(set(evidence))))


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument('command', choices=('plan', 'jobs', 'compile', 'admit', 'lock', 'affected', 'publish'))
    parser.add_argument('--catalog', type=Path, required=True)
    parser.add_argument('--root', type=Path, required=True)
    parser.add_argument('--decision', default='merge')
    parser.add_argument('--candidate')
    parser.add_argument('--environment')
    parser.add_argument('--inventory', type=Path)
    parser.add_argument('--profile', type=Path, help='independently approved profile declaration')
    parser.add_argument('--approved-lock', type=Path)
    parser.add_argument('--findings', type=Path)
    parser.add_argument('--system-plan', type=Path)
    parser.add_argument('--base', help='committed tree for affected selection')
    parser.add_argument('--revision', help='candidate committed tree for affected selection')
    parser.add_argument('--owner')
    parser.add_argument('--workspace', type=Path)
    parser.add_argument('--policy', type=Path)
    parser.add_argument('--trudag', default='trudag')
    args = parser.parse_args(argv)
    try:
        report = scan(Config(args.root))
        admission = load_catalog(args.catalog, args.root, report, planning=args.command == 'plan',
                                 approved_profile=read_document(args.profile) if args.profile else None)
        if args.command == 'plan':
            result = {'status': 'static-plan-only', 'operations': sorted(admission.operations),
                      'missing_selectors': admission.missing_selectors}
            if bindings := completion_bindings(admission):
                result['completion'] = bindings
        elif args.command == 'lock':
            result = contract_lock(admission)
        elif args.command in ('admit', 'affected', 'publish'):
            require(all((args.inventory, args.approved_lock, args.findings)), 'protected inventory, approved lock and findings required')
            inventory, approved_lock, findings = map(read_document, (args.inventory, args.approved_lock, args.findings))
            if args.command == 'admit':
                admit(admission, inventory, approved_lock, findings)
                result = {'status': 'static-admission-only', 'operations': sorted(admission.operations)}
            elif args.command == 'affected':
                from delivery_assurance_systems import load_plan, changed_paths
                require(all((args.system_plan, args.base, args.revision)), 'protected system plan and committed tree pair required')
                systems, global_paths = load_plan(args.system_plan)
                changes = changed_paths(args.root, args.base, args.revision, 60)
                selected, reason = select_affected(admission, inventory, approved_lock, findings, systems, global_paths, changes)
                result = {'status': 'affected-plan-only', 'operations': sorted(selected.operations), 'reason': reason}
            else:
                require(all((args.owner, args.workspace, args.policy)), 'protected graph owner, staging workspace and policy required')
                leaves = publish_graph(admission, inventory, approved_lock, findings, args.owner, args.workspace, args.policy,
                                       args.decision, trudag=args.trudag)
                result = {'status': 'staged-graph-published-not-verified', 'leaves': leaves}
        elif args.command == 'compile':
            from dataclasses import asdict
            result = {'status': 'preview-only', 'leaves': [asdict(leaf) for leaf in compile_outcomes(admission, args.decision)],
                      'graph': graph_preview(admission, args.decision)}
        else:
            result = plan_jobs(admission, args.decision, args.candidate, args.environment)
        print(json.dumps(result, sort_keys=True, indent=2))
        return 0
    except (GateError, TypeError, ValueError, OSError, RecursionError) as error:
        print(f'outcomes: {error}', file=sys.stderr)
        return 2
