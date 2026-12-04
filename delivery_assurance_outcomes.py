"""Owner-local outcome declarations and deterministic evidence bindings.

The caller supplies protected declarations and attested observations. This module
never executes a selector or promotes candidate-owned test output to evidence.
"""

from __future__ import annotations

import argparse
from dataclasses import dataclass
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


def proof_definition(value):
    required = ('adapter', 'selector', 'scenario', 'mode', 'decision', 'criteria', 'assertions',
                'observes', 'dependencies', 'definition_files', 'fixtures', 'resource_profile')
    mapping(value, required, ('control', 'requires'))
    result = dict(value)
    for key in ('adapter', 'scenario', 'decision', 'resource_profile'):
        ident(value[key])
    prose(value['selector'])
    for key in ('criteria', 'assertions', 'observes', 'dependencies', 'fixtures'):
        result[key] = identifiers(value[key])
    require(isinstance(value['definition_files'], list) and value['definition_files'], 'missing proof definition files')
    for path in value['definition_files']:
        prose(path)
    require(len(set(value['definition_files'])) == len(value['definition_files']), 'duplicate definition file')
    result['definition_files'] = sorted(value['definition_files'])
    if 'requires' in value:
        require(False, 'evidence capabilities require protected adapter registration')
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


def contract_definition(raw, operation, owner, phases, proofs, report):
    versioned(raw, ('operation', 'owner', 'entrypoint', 'significance', 'boundaries', 'effects', 'scenarios', 'clauses'), ('dispositions',))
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
            qualified.add((against, assertion))
        require(qualified == positive, f'{key}: unqualified positive assertion')
        clauses[key] = clause
    require(any(c['kind'] == 'outcome' for c in clauses.values()), f'{operation}: no business outcome')
    require(all((s, e) in covered for s, sc in scenarios.items() for e in sc['effects']), f'{operation}: uncovered scenario/effect')
    require(not raw.get('dispositions'), 'dispositions require a supported protected profile')
    result = dict(raw)
    result['significance'] = identifiers(raw['significance'])
    result['scenarios'] = {key: {**value, 'effects': identifiers(value['effects'])} for key, value in scenarios.items()}
    result['clauses'] = [dict(clause, effects=identifiers(clause['effects']), criteria=identifiers(clause['criteria']),
                              proofs={key: sorted(value, key=lambda row: (row['proof'], row['assertion'])) for key, value in clause['proofs'].items()},
                              negative=sorted(clause['negative'], key=lambda row: (row['proof'], row['assertion'], row['against'])))
                         for clause in sorted(clauses.values(), key=lambda row: row['id'])]
    return result


def load_catalog(path, root, report: Report, phases=('merge', 'pre-release'), planning=False):
    catalog = versioned(read_document(path), ('profile', 'operations', 'proof_registries', 'exclusions'))
    require(catalog['profile'] == 'deterministic-pilot-v1', 'unsupported profile; initial pilot only')
    require(catalog['exclusions'] == [], 'exclusions require protected approval integration')
    proofs = {}
    require(isinstance(catalog['proof_registries'], list) and catalog['proof_registries'], 'missing proof registries')
    for location in catalog['proof_registries']:
        registry = versioned(read_document(contained(path.parent, location)), ('proofs',))
        for key, value in named(registry['proofs']).items():
            require(key not in proofs, f'duplicate proof {key}')
            proofs[key] = proof_definition(value)
    missing = []
    fingerprints = {}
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
        fingerprints[key] = digest({'declaration': definition, 'inputs': inputs, 'checks': checks}, 'proof')
    require(planning or not missing, f'unresolved native definitions: {missing}')
    operations = {}
    for operation, entry in named(catalog['operations']).items():
        mapping(entry, ('system', 'contract', 'anchors'))
        owner = ident(entry['system'])
        require(isinstance(entry['anchors'], list) and entry['anchors'], f'{operation}: missing anchors')
        for anchor in entry['anchors']:
            contained(root, anchor)
        raw = read_document(contained(path.parent, entry['contract']))
        operations[operation] = contract_definition(raw, operation, owner, phases, proofs, report)
    return Admission(operations, proofs, tuple(sorted(missing)), fingerprints, {key: value.digest for key, value in report.criteria.items()}, tuple(phases))



def contract_lock(admission):
    """Deterministic meanings for protected review; generating this grants no approval."""
    return {'version': 1, 'operations': {key: digest(value, 'contract') for key, value in sorted(admission.operations.items())},
            'proofs': dict(sorted(admission.definition_digests.items())),
            'criteria': {key: admission.criterion_digests[key] for key in sorted({criterion for operation in admission.operations.values() for clause in operation['clauses'] for criterion in clause['criteria']})}}


def admit(admission, inventory, approved_lock, findings):
    """Check protected pilot inventory, approved definitions and current open findings.

    Scope of this pilot is the full inventory; exclusions, partial selection and
    additional capabilities require a future protected profile implementation.
    """
    versioned(inventory, ('operations',))
    operations = named(inventory['operations'])
    require(set(operations) == set(admission.operations), 'inventory and active contracts differ')
    for name, owner in operations.items():
        require(owner == admission.operations[name]['owner'], f'{name}: inventory owner mismatch')
    require(not admission.missing_selectors, 'unresolved native definitions')
    require(approved_lock == contract_lock(admission), 'definitions differ from approved lock')
    versioned(findings, ('open',))
    require(findings['open'] == [], 'open semantic findings block admission')
    return admission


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
    leaves = []
    for operation, contract in sorted(admission.operations.items()):
        for clause in sorted(contract['clauses'], key=lambda row: row['id']):
            key = [operation, clause['id'], decision]
            stem = re.sub(r'[^A-Z0-9]+', '_', '-'.join(key).upper())[:120]
            leaf_id = f"OUTEVAL-{stem}-{digest(key, 'leaf-id')[-16:].upper()}"
            controls = [item for item in clause['negative'] if admission.proofs[item['proof']]['decision'] == decision]
            references = sorted({item['proof'] for item in clause['proofs'][decision] + controls})
            fingerprint = digest({'key': key, 'contract': contract, 'proofs': {proof: admission.definition_digests[proof] for proof in references},
                                  'criteria': {criterion: admission.criterion_digests[criterion] for criterion in clause['criteria']}}, 'leaf')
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
    for key, value in desired.items():
        path = workspace / f'{key}.md'
        require(path.is_file() and path.read_text(encoding='utf-8') == value['item'], f'{key}: stale/missing generated TSF item')
        for claim in value['parents']:
            require((workspace / f'{claim}.md').is_file(), f'{key}: missing local criterion parent {claim}')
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
                set(row.boundaries) != set(expected['observes']) or not row.assertion_definition or not row.evidence or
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
    parser.add_argument('command', choices=('plan', 'jobs', 'compile', 'admit', 'lock'))
    parser.add_argument('--catalog', type=Path, required=True)
    parser.add_argument('--root', type=Path, required=True)
    parser.add_argument('--decision', default='merge')
    parser.add_argument('--candidate')
    parser.add_argument('--environment')
    parser.add_argument('--inventory', type=Path)
    parser.add_argument('--approved-lock', type=Path)
    parser.add_argument('--findings', type=Path)
    args = parser.parse_args(argv)
    try:
        report = scan(Config(args.root))
        admission = load_catalog(args.catalog, args.root, report, planning=args.command == 'plan')
        if args.command == 'plan':
            result = {'status': 'static-plan-only', 'operations': sorted(admission.operations),
                      'missing_selectors': admission.missing_selectors}
        elif args.command == 'lock':
            result = contract_lock(admission)
        elif args.command == 'admit':
            require(all((args.inventory, args.approved_lock, args.findings)), 'protected inventory, approved lock and findings required')
            admit(admission, read_document(args.inventory), read_document(args.approved_lock), read_document(args.findings))
            result = {'status': 'static-admission-only', 'operations': sorted(admission.operations)}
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
