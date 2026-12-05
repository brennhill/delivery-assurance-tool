"""Project-owned resource safety obligations, using existing Outcome proof bindings."""

from collections.abc import Collection
from dataclasses import dataclass, field
from types import MappingProxyType

from delivery_assurance.outcomes.native_receipt.native_receipt_domain import ADAPTER, CAPABILITY
from delivery_assurance.outcomes.outcome_declaration.outcome_declaration_domain import (
    Declaration,
    ident,
    mapping,
    named,
    prose,
    require,
)
from delivery_assurance.platform.documents import GateError

# Units describe the measured quantity; numeric budgets belong to the project.
UNITS = MappingProxyType(
    {
        "memory": frozenset({"bytes", "mib"}),
        "cpu-time": frozenset({"milliseconds", "seconds"}),
        "elapsed-time": frozenset({"milliseconds", "seconds"}),
        "io-bytes": frozenset({"bytes", "mib"}),
        "io-operations": frozenset({"count"}),
        "concurrency": frozenset({"count"}),
    }
)
INPUT_PROCESSING_MODES = ("streaming", "bounded", "not-applicable")
RESOURCE_CLAUSE_KINDS = ("invariant", "preservation")
MIN_WORKLOAD_SIZES = 2


def integer(value: object, name: str, minimum: int = 1) -> None:
    require(type(value) is int and value >= minimum, f"{name}: expected integer >= {minimum}")


def validate_workload(raw: Declaration) -> None:
    """Require increasing workload sizes and the input limit that matches the processing mode."""
    mode = raw["input_processing"]
    require(mode in INPUT_PROCESSING_MODES, "invalid input processing mode")
    workload = mapping(
        raw["workload"],
        ("unit", "sizes", "description"),
        ("max_input_units", "input_limit_clause", "not_applicable_reason"),
    )
    ident(workload["unit"])
    prose(workload["description"])
    sizes = workload["sizes"]
    require(
        isinstance(sizes, list) and len(sizes) >= MIN_WORKLOAD_SIZES,
        "resource growth requires at least two workload sizes",
    )
    for size in sizes:
        integer(size, "workload size")
    require(sizes == sorted(set(sizes)), "workload sizes must be strictly increasing")
    if mode == "bounded":
        integer(workload.get("max_input_units"), "maximum input units")
        require(
            sizes[-1] == workload["max_input_units"],
            "bounded workload must test maximum admitted input size",
        )
        ident(workload.get("input_limit_clause"))
    else:
        require(
            "max_input_units" not in workload and "input_limit_clause" not in workload,
            "input limit proof belongs to bounded input processing",
        )
    if mode == "not-applicable":
        prose(workload.get("not_applicable_reason"))
    else:
        require("not_applicable_reason" not in workload, "contradictory input applicability")


def validate_limits(raw: Declaration) -> None:
    """Require compatible metric units, growth within maximum and a memory ceiling for input."""
    limits = named(raw["limits"])
    memory = False
    for name, limit in limits.items():
        mapping(limit, ("metric", "unit", "scope", "maximum", "max_growth"))
        metric, unit = ident(limit["metric"]), ident(limit["unit"])
        require(
            unit in UNITS.get(metric, frozenset()), f"{name}: incompatible resource metric and unit"
        )
        prose(limit["scope"])
        integer(limit["maximum"], f"{name} maximum", 0)
        integer(limit["max_growth"], f"{name} maximum growth", 0)
        require(limit["max_growth"] <= limit["maximum"], f"{name}: growth exceeds maximum")
        memory |= metric == "memory"
    require(
        raw["input_processing"] == "not-applicable" or memory,
        "streaming/bounded input processing requires a measured memory ceiling",
    )


def validate_resource_inventory(operations: dict[str, Declaration], inventory: Declaration) -> None:
    """Require the protected resource inventories to name exactly the classified contracts."""
    intensive = {name for name, contract in operations.items() if "resources" in contract}
    cancellable = {
        name
        for name in intensive
        if "not_applicable" not in operations[name]["resources"]["cancellation"]
    }
    for inventory_field, classified in (
        ("resource_intensive_operations", intensive),
        ("cancellable_resource_operations", cancellable),
    ):
        require(
            not intensive or inventory_field in inventory,
            f"missing protected {inventory_field} inventory",
        )
        declared = inventory.get(inventory_field, [])
        require(isinstance(declared, list), f"invalid protected {inventory_field} inventory")
        approved = {ident(name) for name in declared}
        require(
            len(approved) == len(declared) and approved == classified,
            f"protected {inventory_field} inventory and contracts differ",
        )


def _base_selector(proof: Declaration) -> str:
    return str(proof["selector"]).split("[", 1)[0]


@dataclass
class _ResourceBinder:
    """Bind each resource obligation to its own clause and its own native selector."""

    clauses: dict[str, Declaration]
    proofs: dict[str, Declaration]
    contract_path: str
    used_clauses: set[str] = field(default_factory=set)
    used_selectors: dict[str, str] = field(default_factory=dict)

    def bind(self, clause_id: object, observed: Collection[str]) -> None:
        key = ident(clause_id)
        require(
            key in self.clauses and key not in self.used_clauses,
            "resource obligations require independent assertion clauses",
        )
        self.used_clauses.add(key)
        clause = self.clauses[key]
        require(
            clause["kind"] in RESOURCE_CLAUSE_KINDS, "resource proof must assert a safety invariant"
        )
        for rows in (*clause["proofs"].values(), clause["negative"]):
            for row in rows:
                self._check_proof(key, row, observed)

    def _check_proof(self, key: str, row: Declaration, observed: Collection[str]) -> None:
        proof = self.proofs[row["proof"]]
        require(
            set(observed) <= set(proof["observes"]), f"{key}: resource proof misses actual boundary"
        )
        require(
            proof["adapter"] == ADAPTER
            and CAPABILITY in proof.get("requires", ())
            and len(proof["assertions"]) == 1,
            f"{key}: resource proof lacks exact native test capability",
        )
        require(
            self.contract_path in proof["definition_files"],
            f"{key}: resource budget not bound to native oracle",
        )
        base = _base_selector(proof)
        require(
            "::" in base and self.used_selectors.setdefault(base, key) == key,
            "resource obligations require independent native selectors",
        )
        if proof["mode"] == "negative-control":
            paired = self.proofs[row["against"]]
            require(
                base == _base_selector(paired)
                and proof["selector"] != paired["selector"]
                and proof["definition_files"] == paired["definition_files"],
                "resource counterexample must use same native oracle with distinct case",
            )


def _boundary(contract: Declaration, value: object) -> str:
    key = ident(value)
    require(key in contract["boundaries"], "unknown resource proof boundary")
    return key


def _bind_responsiveness(
    raw: Declaration, contract: Declaration, binder: _ResourceBinder, bound: tuple[str, str]
) -> None:
    responsiveness = mapping(
        raw["responsiveness"], ("operation", "boundary", "max_elapsed_ms", "clause")
    )
    require(
        ident(responsiveness["operation"]) != contract["operation"],
        "responsiveness must observe an unrelated operation",
    )
    integer(responsiveness["max_elapsed_ms"], "unrelated operation latency")
    unrelated = _boundary(contract, responsiveness["boundary"])
    require(unrelated not in bound, "unrelated operation requires a distinct boundary")
    binder.bind(responsiveness["clause"], (*bound, unrelated))


def _bind_cancellation(
    raw: Declaration, contract: Declaration, binder: _ResourceBinder, execution: str
) -> None:
    cancellation = raw["cancellation"]
    if isinstance(cancellation, dict) and "not_applicable" in cancellation:
        mapping(cancellation, ("not_applicable",))
        prose(cancellation["not_applicable"])
        return
    mapping(
        cancellation,
        ("preserve_resources_until_execution_stops", "boundary", "release_boundary", "clause"),
    )
    require(
        cancellation["preserve_resources_until_execution_stops"] is True,
        "cancellation must preserve resources until execution stops",
    )
    binder.bind(
        cancellation["clause"],
        (
            execution,
            _boundary(contract, cancellation["boundary"]),
            _boundary(contract, cancellation["release_boundary"]),
        ),
    )


def resource_definition(
    raw: object,
    contract: Declaration,
    clauses: dict[str, Declaration],
    proofs: dict[str, Declaration],
    contract_path: str | None,
) -> Declaration:
    """Validate shape, limits, boundary coverage and independent native proof plans."""
    resources = mapping(
        raw,
        (
            "input_processing",
            "workload",
            "limits",
            "max_concurrent_per_worker",
            "execution_boundary",
            "scaling_clause",
            "admission",
            "responsiveness",
            "cancellation",
        ),
    )
    validate_workload(resources)
    validate_limits(resources)
    integer(resources["max_concurrent_per_worker"], "per-worker concurrency limit")
    if contract_path is None:
        raise GateError("resource contract must be a candidate-bound proof input")
    binder = _ResourceBinder(clauses, proofs, contract_path)
    execution = _boundary(contract, resources["execution_boundary"])
    binder.bind(resources["scaling_clause"], (execution,))
    admission = mapping(resources["admission"], ("boundary", "clause"))
    admission_boundary = _boundary(contract, admission["boundary"])
    binder.bind(admission["clause"], (admission_boundary, execution))
    if resources["input_processing"] == "bounded":
        binder.bind(resources["workload"]["input_limit_clause"], (admission_boundary, execution))
    _bind_responsiveness(resources, contract, binder, (admission_boundary, execution))
    _bind_cancellation(resources, contract, binder, execution)
    return resources
