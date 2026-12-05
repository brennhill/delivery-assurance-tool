"""Project-owned resource safety obligations, using existing Outcome proof bindings."""

from delivery_assurance_outcomes import ident, mapping, named, prose, require

# Units describe the measured quantity; numeric budgets belong to the project.
UNITS = {
    'memory': {'bytes', 'mib'},
    'cpu-time': {'milliseconds', 'seconds'},
    'elapsed-time': {'milliseconds', 'seconds'},
    'io-bytes': {'bytes', 'mib'},
    'io-operations': {'count'},
    'concurrency': {'count'},
}


def integer(value: object, name: str, minimum: int = 1) -> None:
    require(type(value) is int and value >= minimum, f'{name}: expected integer >= {minimum}')


def validate_workload(raw: dict) -> None:
    mode = raw['input_processing']
    require(mode in ('streaming', 'bounded', 'not-applicable'), 'invalid input processing mode')
    workload = mapping(raw['workload'], ('unit', 'sizes', 'description'),
                       ('max_input_units', 'input_limit_clause', 'not_applicable_reason'))
    ident(workload['unit'])
    prose(workload['description'])
    sizes = workload['sizes']
    require(isinstance(sizes, list) and len(sizes) >= 2, 'resource growth requires at least two workload sizes')
    for size in sizes:
        integer(size, 'workload size')
    require(sizes == sorted(set(sizes)), 'workload sizes must be strictly increasing')
    if mode == 'bounded':
        integer(workload.get('max_input_units'), 'maximum input units')
        require(sizes[-1] == workload['max_input_units'], 'bounded workload must test maximum admitted input size')
        ident(workload.get('input_limit_clause'))
    else:
        require('max_input_units' not in workload and 'input_limit_clause' not in workload,
                'input limit proof belongs to bounded input processing')
    if mode == 'not-applicable':
        prose(workload.get('not_applicable_reason'))
    else:
        require('not_applicable_reason' not in workload, 'contradictory input applicability')


def validate_limits(raw: dict) -> None:
    limits = named(raw['limits'])
    memory = False
    for name, limit in limits.items():
        mapping(limit, ('metric', 'unit', 'scope', 'maximum', 'max_growth'))
        metric, unit = ident(limit['metric']), ident(limit['unit'])
        require(unit in UNITS.get(metric, ()), f'{name}: incompatible resource metric and unit')
        prose(limit['scope'])
        integer(limit['maximum'], f'{name} maximum', 0)
        integer(limit['max_growth'], f'{name} maximum growth', 0)
        require(limit['max_growth'] <= limit['maximum'], f'{name}: growth exceeds maximum')
        memory |= metric == 'memory'
    require(raw['input_processing'] == 'not-applicable' or memory,
            'streaming/bounded input processing requires a measured memory ceiling')


def validate_resource_inventory(operations: dict, inventory: dict) -> None:
    intensive = {name for name, contract in operations.items() if 'resources' in contract}
    cancellable = {name for name in intensive
                   if 'not_applicable' not in operations[name]['resources']['cancellation']}
    for field, classified in (('resource_intensive_operations', intensive),
                              ('cancellable_resource_operations', cancellable)):
        require(not intensive or field in inventory, f'missing protected {field} inventory')
        declared = inventory.get(field, [])
        require(isinstance(declared, list), f'invalid protected {field} inventory')
        approved = {ident(name) for name in declared}
        require(len(approved) == len(declared) and approved == classified,
                f'protected {field} inventory and contracts differ')


def resource_definition(raw: dict, contract: dict, clauses: dict, proofs: dict,
                        contract_path: str | None) -> dict:
    """Validate shape, limits, boundary coverage and independent native proof plans."""
    mapping(raw, ('input_processing', 'workload', 'limits', 'max_concurrent_per_worker',
                  'execution_boundary', 'scaling_clause', 'admission', 'responsiveness', 'cancellation'))
    validate_workload(raw)
    validate_limits(raw)
    integer(raw['max_concurrent_per_worker'], 'per-worker concurrency limit')
    require(contract_path is not None, 'resource contract must be a candidate-bound proof input')
    boundaries = contract['boundaries']
    used_clauses = set()
    used_selectors = {}

    def boundary(value):
        require(ident(value) in boundaries, 'unknown resource proof boundary')
        return value

    def bind(clause_id, observed):
        require(ident(clause_id) in clauses and clause_id not in used_clauses,
                'resource obligations require independent assertion clauses')
        used_clauses.add(clause_id)
        clause = clauses[clause_id]
        require(clause['kind'] in ('invariant', 'preservation'), 'resource proof must assert a safety invariant')
        for rows in (*clause['proofs'].values(), clause['negative']):
            for row in rows:
                proof = proofs[row['proof']]
                require(set(observed) <= set(proof['observes']), f'{clause_id}: resource proof misses actual boundary')
                require(proof['adapter'] == 'native-test-v1' and 'native-test-result-v1' in proof.get('requires', ())
                        and len(proof['assertions']) == 1, f'{clause_id}: resource proof lacks exact native test capability')
                require(contract_path in proof['definition_files'], f'{clause_id}: resource budget not bound to native oracle')
                base = proof['selector'].split('[', 1)[0]
                require('::' in base and used_selectors.setdefault(base, clause_id) == clause_id,
                        'resource obligations require independent native selectors')
                if proof['mode'] == 'negative-control':
                    paired = proofs[row['against']]
                    require(base == paired['selector'].split('[', 1)[0] and proof['selector'] != paired['selector']
                            and proof['definition_files'] == paired['definition_files'],
                            'resource counterexample must use same native oracle with distinct case')

    execution = boundary(raw['execution_boundary'])
    bind(raw['scaling_clause'], (execution,))
    admission = mapping(raw['admission'], ('boundary', 'clause'))
    admission_boundary = boundary(admission['boundary'])
    bind(admission['clause'], (admission_boundary, execution))
    if raw['input_processing'] == 'bounded':
        bind(raw['workload']['input_limit_clause'], (admission_boundary, execution))
    responsiveness = mapping(raw['responsiveness'], ('operation', 'boundary', 'max_elapsed_ms', 'clause'))
    require(ident(responsiveness['operation']) != contract['operation'], 'responsiveness must observe an unrelated operation')
    integer(responsiveness['max_elapsed_ms'], 'unrelated operation latency')
    unrelated = boundary(responsiveness['boundary'])
    require(unrelated not in (admission_boundary, execution), 'unrelated operation requires a distinct boundary')
    bind(responsiveness['clause'], (admission_boundary, execution, unrelated))
    cancellation = raw['cancellation']
    if isinstance(cancellation, dict) and 'not_applicable' in cancellation:
        mapping(cancellation, ('not_applicable',))
        prose(cancellation['not_applicable'])
    else:
        mapping(cancellation, ('preserve_resources_until_execution_stops', 'boundary', 'release_boundary', 'clause'))
        require(cancellation['preserve_resources_until_execution_stops'] is True,
                'cancellation must preserve resources until execution stops')
        bind(cancellation['clause'], (execution, boundary(cancellation['boundary']),
                                      boundary(cancellation['release_boundary'])))
    return raw
