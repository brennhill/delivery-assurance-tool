"""Owner-local outcome contracts, approved profiles and protected admission.

The caller supplies protected declarations and attested observations. Nothing here executes a
selector or promotes candidate-owned test output to evidence.
"""

import re
from collections.abc import Collection, Mapping
from copy import deepcopy
from dataclasses import dataclass, field, replace
from datetime import UTC, date, datetime
from typing import Protocol

from delivery_assurance.gating.system.system_domain import prefixes
from delivery_assurance.outcomes.authoritative_observation.authoritative_observation_domain import (
    semantic_definition,
)
from delivery_assurance.outcomes.outcome_concurrency.outcome_concurrency_domain import (
    concurrency_definition,
)
from delivery_assurance.outcomes.outcome_declaration.outcome_declaration_domain import (
    Declaration,
    ident,
    identifiers,
    mapping,
    named,
    outcome_digest,
    prose,
    require,
    validate_tree,
    versioned,
)
from delivery_assurance.outcomes.outcome_resources.outcome_resources_domain import (
    resource_definition,
    validate_resource_inventory,
)
from delivery_assurance.outcomes.outcome_surface.outcome_surface_domain import (
    SURFACE_FIELDS,
    surface_definition,
)
from delivery_assurance.platform.documents import FINGERPRINT, GateError, matches

KINDS = frozenset(
    {"outcome", "invariant", "identity", "preservation", "partial", "failure", "recovery"}
)
PILOT_PROFILE = "deterministic-pilot-v1"
DEFAULT_PHASES = ("merge", "pre-release")
PROOF_FIELDS = (
    "adapter",
    "selector",
    "scenario",
    "mode",
    "decision",
    "criteria",
    "assertions",
    "observes",
    "dependencies",
    "definition_files",
    "fixtures",
    "resource_profile",
)
CONTRACT_FIELDS = (
    "operation",
    "owner",
    "entrypoint",
    "significance",
    "boundaries",
    "effects",
    "scenarios",
    "clauses",
    *SURFACE_FIELDS,
)
CONTRACT_VERSION = 2
CLAUSE_FIELDS = (
    "id",
    "kind",
    "scenario",
    "effects",
    "expect",
    "criteria",
    "proofs",
    "negative",
    "conditions",
)
CLAUSE_OPTIONAL = ("domain", "surface", "relation")


@dataclass(frozen=True)
class InventoryExtension:
    """Exact protected extension input and controller-validated normalized metadata."""

    declared: Declaration
    normalized: Declaration
    validator_entrypoint: str
    validator_digest: str
    digest: str


@dataclass(frozen=True)
class Admission:
    """Validated catalog contracts and proof definitions with their digests."""

    operations: dict[str, Declaration]
    proofs: dict[str, Declaration]
    missing_selectors: tuple[str, ...]
    definition_digests: dict[str, str]
    criterion_digests: dict[str, str]
    phases: tuple[str, ...]
    profile_digest: str
    anchors: dict[str, tuple[str, ...]]
    proof_inputs: dict[str, dict[str, str]]
    declaration_paths: tuple[str, ...]
    full_inventory: bool = True
    active_criteria: frozenset[str] = frozenset()
    decided_criteria: dict[str, dict[str, str]] = field(default_factory=dict)
    semantic_coverage: bool = False
    criteria_scan_clean: bool = True
    requirements_digest: str | None = None
    approved_requirements: Declaration | None = None
    inventory_extensions: dict[str, InventoryExtension] = field(default_factory=dict)

    @property
    def extension_digests(self) -> dict[str, str]:
        return {name: entry.digest for name, entry in self.inventory_extensions.items()}


class ExtensionValidator(Protocol):
    """Protected controller-owned, versioned validator; raise on unresolved metadata."""

    @property
    def entrypoint(self) -> str: ...

    @property
    def digest(self) -> str: ...

    def __call__(self, raw: object, core: Admission) -> Declaration: ...


@dataclass(frozen=True)
class ContractScope:
    """What one operation's contract is validated against."""

    operation: str
    owner: str
    phases: tuple[str, ...]
    proofs: dict[str, Declaration]
    active_criteria: frozenset[str]
    """Criteria that are neither pending nor settled by a recorded decision."""
    profile: Declaration
    contract_path: str | None
    """The contract's repository-relative path, or None when it lies outside the root."""


def default_profile(phases: Collection[str] = DEFAULT_PHASES) -> Declaration:
    return {
        "version": 1,
        "id": PILOT_PROFILE,
        "phases": list(phases),
        "obligations": {},
        "capabilities": {},
    }


def _profile_obligation(name: object, obligation: object) -> Declaration:
    ident(name)
    row = mapping(obligation, (), ("kind", "boundary", "capability", "scenario"))
    require(bool(row), f"{name}: empty obligation")
    for value in row.values():
        ident(value)
    require("kind" not in row or row["kind"] in KINDS, f"{name}: unknown clause kind")
    return row


def profile_definition(raw: object) -> Declaration:
    """Normalize an independently approved profile, not a candidate-selected module."""
    profile = versioned(raw, ("id", "phases", "obligations", "capabilities"))
    ident(profile["id"])
    phases = identifiers(profile["phases"])
    require(isinstance(profile["obligations"], dict), "invalid profile obligations")
    obligations = {
        name: _profile_obligation(name, obligation)
        for name, obligation in profile["obligations"].items()
    }
    require(isinstance(profile["capabilities"], dict), "invalid profile capabilities")
    capabilities = {
        ident(adapter): identifiers(values) for adapter, values in profile["capabilities"].items()
    }
    require(
        {row["capability"] for row in obligations.values() if "capability" in row}
        <= {cap for values in capabilities.values() for cap in values},
        "unregistered profile capability",
    )
    return {
        "version": 1,
        "id": profile["id"],
        "phases": phases,
        "obligations": obligations,
        "capabilities": capabilities,
    }


def _clause_proof_names(clause: Declaration) -> set[str]:
    names = {item["proof"] for phase in clause["proofs"].values() for item in phase}
    names.update(item["proof"] for item in clause["negative"])
    return names


def _qualifies(
    clause: Declaration,
    obligation: Declaration,
    contract: Declaration,
    proofs: dict[str, Declaration],
) -> bool:
    if any(clause[key] != obligation[key] for key in ("kind", "scenario") if key in obligation):
        return False
    names = _clause_proof_names(clause)
    if "boundary" in obligation and (
        obligation["boundary"] not in contract["boundaries"]
        or not all(obligation["boundary"] in proofs[name]["observes"] for name in names)
    ):
        return False
    return "capability" not in obligation or all(
        obligation["capability"] in proofs[name].get("requires", ()) for name in names
    )


def _dispositions(contract: Declaration, profile: Declaration) -> list[Declaration]:
    dispositions: dict[str, Declaration] = {}
    raw: list[Declaration] = contract.get("dispositions", [])
    require(isinstance(raw, list), "invalid dispositions")
    for row in raw:
        mapping(row, ("obligation", "status", "reason"), ("approval",))
        key = ident(row["obligation"])
        require(
            key in profile["obligations"] and key not in dispositions,
            "unknown/duplicate disposition",
        )
        prose(row["reason"])
        require(row["status"] in {"not_applicable", "unresolved"}, "invalid disposition status")
        require(row["status"] != "unresolved", f"{key}: unresolved obligation")
        prose(row.get("approval"))
        dispositions[key] = row
    return raw


def validate_obligations(
    contract: Declaration, profile: Declaration, proofs: dict[str, Declaration]
) -> list[Declaration]:
    """Require each profile obligation to be met by a clause or approved as not applicable."""
    raw = _dispositions(contract, profile)
    disposed = {row["obligation"] for row in raw}
    for key, obligation in profile["obligations"].items():
        qualifying = [
            clause
            for clause in contract["clauses"]
            if _qualifies(clause, obligation, contract, proofs)
        ]
        require(
            bool(qualifying) != (key in disposed),
            f"{contract['operation']}: missing or contradictory profile obligation {key}",
        )
    return sorted(raw, key=lambda row: row["obligation"])


def proof_definition(value: object, profile: Declaration) -> Declaration:
    """Normalize one registered proof: a native selector with its scope and inputs."""
    proof = mapping(value, PROOF_FIELDS, ("control", "requires", "semantic"))
    result = dict(proof)
    for key in ("adapter", "scenario", "decision", "resource_profile"):
        ident(proof[key])
    prose(proof["selector"])
    for key in ("criteria", "assertions", "observes", "dependencies", "fixtures"):
        result[key] = identifiers(proof[key])
    files = proof["definition_files"]
    require(isinstance(files, list) and files, "missing proof definition files")
    prefixes(files, "proof definition files")
    require(len(set(files)) == len(files), "duplicate definition file")
    result["definition_files"] = sorted(files)
    if "requires" in proof:
        result["requires"] = identifiers(proof["requires"])
        require(
            set(result["requires"]) <= set(profile["capabilities"].get(proof["adapter"], ())),
            "unregistered evidence capability",
        )
    if "semantic" in proof:
        result["semantic"] = semantic_definition(proof["semantic"])
        require(
            bool(result.get("requires")),
            "semantic proof lacks independently replayable execution capability",
        )
        if proof["adapter"] == "native-test-v1":
            require(
                "native-test-result-v1" in result["requires"],
                "semantic native proof lacks native capability",
            )
        require(
            len(result["assertions"]) == 1, "semantic proof must bind exactly one atomic predicate"
        )
    require(proof["mode"] in {"positive", "negative-control"}, "unknown proof mode")
    if proof["mode"] == "negative-control":
        control = mapping(proof.get("control"), ("against", "perturbation"))
        ident(control["against"])
        prose(control["perturbation"])
    else:
        require("control" not in proof, "positive proof cannot declare a control")
    return result


def binding(raw: object) -> tuple[str, str]:
    """Return the proof and assertion of a positive binding."""
    row = mapping(raw, ("proof", "assertion"))
    return ident(row["proof"]), ident(row["assertion"])


def control_binding(raw: object) -> tuple[str, str, str]:
    """Return the proof, assertion and paired positive proof of a negative control."""
    row = mapping(raw, ("proof", "assertion", "against"))
    return ident(row["proof"]), ident(row["assertion"]), ident(row["against"])


def proof_link(  # noqa: PLR0913, PLR0917 — every part of the link is checked together.
    proof: str,
    assertion: str,
    clause: Declaration,
    proofs: dict[str, Declaration],
    decision: str,
    mode: str,
) -> Declaration:
    """Return the proof a clause binds after checking its mode, decision, assertion and criteria."""
    require(proof in proofs, f"unknown proof {proof}")
    definition = proofs[proof]
    require(
        definition["mode"] == mode and definition["decision"] == decision,
        f"{proof}: wrong mode/decision",
    )
    require(assertion in definition["assertions"], f"{proof}: unknown assertion {assertion}")
    require(
        set(clause["criteria"]) <= set(definition["criteria"]), f"{proof}: missing criterion links"
    )
    return definition


def _scenarios(raw: Declaration) -> Declaration:
    prose(raw["entrypoint"])
    identifiers(raw["significance"])
    for key in ("boundaries", "effects"):
        for description in named(raw[key]).values():
            prose(description)
    scenarios = named(raw["scenarios"])
    for scenario in scenarios.values():
        mapping(scenario, ("context", "effects"))
        prose(scenario["context"])
        require(
            set(identifiers(scenario["effects"])) <= raw["effects"].keys(),
            "unknown scenario effect",
        )
    return scenarios


def _positive_bindings(
    clause: Declaration, key: str, scenario: str, raw: Declaration, scope: ContractScope
) -> set[tuple[str, str]]:
    require(
        isinstance(clause["proofs"], dict) and set(clause["proofs"]) == set(scope.phases),
        f"{key}: missing/unknown phase",
    )
    positive = set()
    for phase, bindings in clause["proofs"].items():
        require(isinstance(bindings, list) and bindings, f"{key}: empty proof phase")
        phase_pairs = [binding(item) for item in bindings]
        require(len(set(phase_pairs)) == len(phase_pairs), f"{key}: duplicate proof binding")
        for proof, assertion in phase_pairs:
            definition = proof_link(proof, assertion, clause, scope.proofs, phase, "positive")
            require(definition["scenario"] == scenario, f"{proof}: mismatched scenario")
            require(
                set(definition["observes"]) <= raw["boundaries"].keys(),
                f"{proof}: unknown boundary",
            )
            positive.add((proof, assertion))
    return positive


def _negative_bindings(
    clause: Declaration, key: str, positive: set[tuple[str, str]], scope: ContractScope
) -> None:
    require(
        isinstance(clause["negative"], list) and clause["negative"],
        f"{key}: missing negative control",
    )
    qualified = set()
    for item in clause["negative"]:
        proof, assertion, against = control_binding(item)
        require((against, assertion) in positive, f"{proof}: missing paired positive")
        paired = scope.proofs[against]
        definition = proof_link(
            proof, assertion, clause, scope.proofs, paired["decision"], "negative-control"
        )
        require(
            definition["control"]["against"] == against
            and definition["scenario"] != paired["scenario"],
            f"{proof}: invalid counterexample",
        )
        require(
            definition["observes"] == paired["observes"], f"{proof}: mismatched control boundaries"
        )
        require(
            definition.get("requires", ()) == paired.get("requires", ()),
            f"{proof}: mismatched control capabilities",
        )
        qualified.add((against, assertion))
    require(qualified == positive, f"{key}: unqualified positive assertion")


def _semantic_domain(clause: Declaration, scope: ContractScope) -> None:
    """Every approved finite case needs an atomic predicate and paired target intervention."""
    domain = set(identifiers(clause["domain"]))
    predicates: set[tuple[str, ...]] = set()
    approved_cases: dict[str, tuple[str, str]] = {}
    for rows in clause["proofs"].values():
        semantics = [
            scope.proofs[row["proof"]]["semantic"]
            for row in rows
            if "semantic" in scope.proofs[row["proof"]]
        ]
        require(len(semantics) == len(rows), "missing authoritative predicate")
        cases = [row["case"] for row in semantics]
        require(set(cases) == domain and len(cases) == len(domain), "incomplete finite domain")
        require(
            all(row["intervention"] == "none" and not row["control_changes"] for row in semantics),
            "positive has intervention",
        )
        cases_in_phase = {
            row["case"]: (row["case_definition_digest"], row["coverage"]) for row in semantics
        }
        require(
            not approved_cases or approved_cases == cases_in_phase,
            "case definitions or coverage differ across phases",
        )
        approved_cases = cases_in_phase
        predicates.update(
            (
                row["predicate"],
                row["predicate_digest"],
                row["predicate_entrypoint"],
                row["control_entrypoint"],
                row["case_entrypoint"],
            )
            for row in semantics
        )
    require(len(predicates) == 1, "clause must use one atomic predicate across cases and phases")
    for row in clause["negative"]:
        good = scope.proofs[row["against"]]["semantic"]
        bad = scope.proofs[row["proof"]].get("semantic")
        require(
            bad is not None
            and bad["intervention"] != "none"
            and all(
                bad[key] == good[key]
                for key in good
                if key not in {"intervention", "control_changes"}
            ),
            "control is not the same target predicate and domain case",
        )


def _clause(
    clause: object,
    raw: Declaration,
    scenarios: Declaration,
    scope: ContractScope,
    covered: set[tuple[str, str]],
) -> Declaration:
    row = mapping(clause, CLAUSE_FIELDS, CLAUSE_OPTIONAL)
    key = ident(row["id"])
    require(row["kind"] in KINDS, f"{key}: unknown clause kind")
    scenario = ident(row["scenario"])
    require(scenario in scenarios, f"{key}: unknown scenario")
    effects = identifiers(row["effects"])
    require(set(effects) <= set(scenarios[scenario]["effects"]), f"{key}: unknown effect")
    covered.update((scenario, effect) for effect in effects)
    prose(row["expect"])
    for criterion in identifiers(row["criteria"]):
        require(criterion in scope.active_criteria, f"{key}: criterion {criterion} not active")
    positive = _positive_bindings(row, key, scenario, raw, scope)
    _negative_bindings(row, key, positive, scope)
    if "domain" in row:
        _semantic_domain(row, scope)
    return row


def _clauses(
    raw: Declaration, scenarios: Declaration, scope: ContractScope
) -> dict[str, Declaration]:
    require(isinstance(raw["clauses"], list) and raw["clauses"], "missing clauses")
    clauses: dict[str, Declaration] = {}
    covered: set[tuple[str, str]] = set()
    for clause in raw["clauses"]:
        mapping(clause, CLAUSE_FIELDS, CLAUSE_OPTIONAL)
        key = ident(clause["id"])
        require(key not in clauses, f"duplicate clause {key}")
        clauses[key] = _clause(clause, raw, scenarios, scope, covered)
    operation = scope.operation
    require(
        any(c["kind"] == "outcome" for c in clauses.values()), f"{operation}: no business outcome"
    )
    require(
        all((s, e) in covered for s, sc in scenarios.items() for e in sc["effects"]),
        f"{operation}: uncovered scenario/effect",
    )
    return clauses


def _normalized_clause(clause: Declaration) -> Declaration:
    return dict(
        clause,
        effects=identifiers(clause["effects"]),
        criteria=identifiers(clause["criteria"]),
        conditions=identifiers(clause["conditions"]),
        **({"domain": identifiers(clause["domain"])} if "domain" in clause else {}),
        proofs={
            key: sorted(value, key=lambda row: (row["proof"], row["assertion"]))
            for key, value in clause["proofs"].items()
        },
        negative=sorted(
            clause["negative"], key=lambda row: (row["proof"], row["assertion"], row["against"])
        ),
    )


def contract_definition(raw: object, scope: ContractScope) -> Declaration:
    """Validate and normalize one operation's contract against its catalog scope."""
    operation = scope.operation
    require(
        not (isinstance(raw, dict) and raw.get("version") == 1),
        f"{operation}: contract version 1 is no longer accepted; version 2 declares surfaces, "
        "conditions and relations, and each clause names its surface and conditions",
    )
    contract = versioned(
        raw, CONTRACT_FIELDS, ("dispositions", "concurrency", "resources"), CONTRACT_VERSION
    )
    require(
        contract["operation"] == operation and contract["owner"] == scope.owner,
        f"{operation}: catalog identity mismatch",
    )
    scenarios = _scenarios(contract)
    clauses = _clauses(contract, scenarios, scope)
    result = dict(contract)
    result.update(surface_definition(contract, clauses))
    require(
        "asynchronous" not in contract["significance"] or "concurrency" in contract,
        f"{operation}: significant asynchronous operation lacks concurrency invariants",
    )
    if "concurrency" in contract:
        result["concurrency"] = concurrency_definition(
            contract["concurrency"], contract, clauses, scope.proofs
        )
    require(
        ("resource-intensive" in contract["significance"]) == ("resources" in contract),
        f"{operation}: resource-intensive classification requires a resource contract",
    )
    if "resources" in contract:
        result["resources"] = resource_definition(
            contract["resources"], contract, clauses, scope.proofs, scope.contract_path
        )
    dispositions = validate_obligations(contract, scope.profile, scope.proofs)
    if "dispositions" in contract:
        result["dispositions"] = dispositions
    result["significance"] = identifiers(contract["significance"])
    result["scenarios"] = {
        key: {**value, "effects": identifiers(value["effects"])} for key, value in scenarios.items()
    }
    result["clauses"] = [
        _normalized_clause(clause) for clause in sorted(clauses.values(), key=lambda row: row["id"])
    ]
    return result


def contract_lock(
    admission: Admission, *, extension_digests: Mapping[str, str] | None = None
) -> Declaration:
    """Deterministic meanings for protected review; generating this grants no approval."""
    criteria = sorted(
        {
            criterion
            for operation in admission.operations.values()
            for clause in operation["clauses"]
            for criterion in clause["criteria"]
        }
    )
    extensions = (
        admission.extension_digests if extension_digests is None else dict(extension_digests)
    )
    return {
        "version": 1,
        "profile": admission.profile_digest,
        **({"extensions": extensions} if extensions else {}),
        "anchors": {key: list(value) for key, value in admission.anchors.items()},
        "operations": {
            key: outcome_digest(value, "contract")
            for key, value in sorted(admission.operations.items())
        },
        "proofs": dict(sorted(admission.definition_digests.items())),
        "criteria": {key: admission.criterion_digests[key] for key in criteria},
    }


def _check_async_inventory(admission: Admission, inventory: Declaration) -> None:
    declared = inventory.get("asynchronous_operations", [])
    require(isinstance(declared, list), "invalid protected async inventory")
    asynchronous = {
        name
        for name, contract in admission.operations.items()
        if "asynchronous" in contract["significance"] or "concurrency" in contract
    }
    approved_async = {ident(name) for name in declared}
    require(
        len(approved_async) == len(declared) and approved_async == asynchronous,
        "protected asynchronous inventory and contracts differ",
    )


def semantic_claims(admission: Admission) -> Declaration:
    """Exact proposed atomic criterion-to-claim/case inventory for independent approval."""
    claims: Declaration = {}
    for operation, contract in admission.operations.items():
        for clause in contract["clauses"]:
            if "domain" not in clause:
                continue
            first = clause["proofs"][admission.phases[0]]
            definitions = [admission.proofs[row["proof"]]["semantic"] for row in first]
            descriptor = {
                "predicate": definitions[0]["predicate"],
                "predicate_digest": definitions[0]["predicate_digest"],
                "predicate_entrypoint": definitions[0]["predicate_entrypoint"],
                "control_entrypoint": definitions[0]["control_entrypoint"],
                "case_entrypoint": definitions[0]["case_entrypoint"],
                "cases": {
                    row["case"]: {
                        "definition_digest": row["case_definition_digest"],
                        "coverage": row["coverage"],
                    }
                    for row in definitions
                },
            }
            for criterion in clause["criteria"]:
                claims.setdefault(criterion, {})[f"{operation}/{clause['id']}"] = descriptor
    return claims


def _require_semantic_coverage(admission: Admission, raw: object) -> None:
    """Protected requirements snapshot must cover every known requirement, including history."""
    require(admission.criteria_scan_clean, "criteria scan incomplete or invalid")
    requirements = versioned(raw, ("criteria", "supersessions", "claims"))
    require(
        requirements["criteria"] == admission.criterion_digests, "requirements snapshot differs"
    )
    supersessions = requirements["supersessions"]
    require(isinstance(supersessions, dict), "invalid supersessions")
    covered = {
        criterion
        for operation in admission.operations.values()
        for clause in operation["clauses"]
        for criterion in clause["criteria"]
    }
    require(covered == admission.active_criteria, "incomplete active criteria coverage")
    require(
        requirements["claims"] == semantic_claims(admission),
        "approved atomic claim or finite case inventory differs",
    )
    require(
        set(supersessions) == set(admission.criterion_digests) - covered
        and set(supersessions) <= admission.decided_criteria.keys(),
        "unresolved or unapproved historical criteria",
    )
    for criterion, row in supersessions.items():
        mapping(row, ("replacement", "approval", "reason"))
        decision = admission.decided_criteria[criterion]
        require(
            row["approval"] == decision["record"], "supersession approval not the recorded decision"
        )
        require(
            "review" not in decision
            or date.fromisoformat(decision["review"]) >= datetime.now(UTC).date(),
            "supersession review expired",
        )
        require(row["replacement"] in covered, "supersession lacks active replacement")
        prose(row["approval"])
        prose(row["reason"])
    require(
        all("domain" in clause for op in admission.operations.values() for clause in op["clauses"]),
        "operation clauses lack approved finite domain",
    )


def _validated_inventory(admission: Admission, inventory: object) -> tuple[Admission, Declaration]:
    """Validate core inventory and retain exact approved requirements for extension review."""
    require(admission.full_inventory, "full approved inventory required for admission")
    approved = versioned(
        inventory,
        ("operations",),
        (
            "asynchronous_operations",
            "resource_intensive_operations",
            "cancellable_resource_operations",
            "requirements",
            "extensions",
        ),
    )
    operations = named(approved["operations"])
    require(set(operations) == set(admission.operations), "inventory and active contracts differ")
    for name, owner in operations.items():
        require(owner == admission.operations[name]["owner"], f"{name}: inventory owner mismatch")
    _check_async_inventory(admission, approved)
    validate_resource_inventory(admission.operations, approved)
    require(not admission.missing_selectors, "unresolved native definitions")
    if "requirements" in approved:
        _require_semantic_coverage(admission, approved["requirements"])
        admission = replace(
            admission,
            semantic_coverage=True,
            requirements_digest=outcome_digest(approved["requirements"], "requirements"),
            approved_requirements=deepcopy(approved["requirements"]),
        )
    elif admission.semantic_coverage or admission.requirements_digest is not None:
        admission = replace(
            admission, semantic_coverage=False, requirements_digest=None, approved_requirements=None
        )
    return admission, approved


def _extension_digest(
    name: str, declared: Declaration, normalized: Declaration, entrypoint: str, digest: str
) -> str:
    return outcome_digest(
        {
            "namespace": name,
            "validator_entrypoint": entrypoint,
            "validator_digest": digest,
            "declared": declared,
            "normalized": normalized,
        },
        "inventory-extension",
    )


def _extension_records(
    admission: Admission, raw: object, validators: Mapping[str, ExtensionValidator] | None
) -> dict[str, InventoryExtension]:
    registered = dict(validators or {})
    if not isinstance(raw, dict):
        raise GateError("invalid inventory extensions")
    require(set(raw) == set(registered), "missing or unknown protected inventory extension")
    require(
        set(admission.inventory_extensions) <= set(registered),
        "previously admitted extension validation missing",
    )
    result: dict[str, InventoryExtension] = {}
    if not registered:
        return result
    # A validator sees core admission and its approved requirements, not another extension's output.
    core = replace(admission, inventory_extensions={})
    for name, validator in sorted(registered.items()):
        require(
            re.fullmatch(r"[a-z][a-z0-9-]*(?:/[a-z][a-z0-9-]*)*/v[1-9][0-9]*", name),
            "invalid inventory extension namespace/version",
        )
        declared = raw[name]
        require(isinstance(declared, dict), f"{name}: extension must be an object")
        validate_tree(declared)
        try:
            entrypoint = prose(validator.entrypoint)
            digest = validator.digest
            require(matches(FINGERPRINT, digest), f"{name}: invalid approved validator digest")
            normalized = validator(deepcopy(declared), deepcopy(core))
            require(
                validator.entrypoint == entrypoint and validator.digest == digest,
                f"{name}: extension validator identity changed",
            )
        except Exception as error:  # Protected project validator failure blocks admission.
            raise GateError(f"{name}: extension validation failed: {error}") from error
        require(isinstance(normalized, dict), f"{name}: invalid normalized extension")
        validate_tree(normalized)
        result[name] = InventoryExtension(
            deepcopy(declared),
            deepcopy(normalized),
            entrypoint,
            digest,
            _extension_digest(name, declared, normalized, entrypoint, digest),
        )
    return result


def extension_lock(
    admission: Admission, inventory: object, extension_validators: Mapping[str, ExtensionValidator]
) -> dict[str, str]:
    """Preview the extension digests for independent approval; grants no authority."""
    core, approved = _validated_inventory(admission, inventory)
    records = _extension_records(core, approved.get("extensions", {}), extension_validators)
    return {name: row.digest for name, row in records.items()}


def validate_extension_identity(admission: Admission) -> None:
    """Refuse mutated extension/requirements metadata before graph compilation."""
    if not admission.inventory_extensions:
        return
    require(
        (admission.approved_requirements is None) == (admission.requirements_digest is None),
        "approved requirements identity missing",
    )
    if admission.approved_requirements is not None:
        validate_tree(admission.approved_requirements)
        require(
            admission.requirements_digest
            == outcome_digest(admission.approved_requirements, "requirements"),
            "approved requirements changed after extension admission",
        )
    for name, row in admission.inventory_extensions.items():
        validate_tree(row.declared)
        validate_tree(row.normalized)
        require(
            row.digest
            == _extension_digest(
                name, row.declared, row.normalized, row.validator_entrypoint, row.validator_digest
            ),
            f"{name}: admitted extension identity changed",
        )


def revalidate_inventory_extensions(
    admission: Admission, extension_validators: Mapping[str, ExtensionValidator] | None
) -> None:
    """Require fresh controller validation of exactly the admitted extension metadata."""
    if not admission.inventory_extensions and not extension_validators:
        return
    validate_extension_identity(admission)
    records = _extension_records(
        admission,
        {name: row.declared for name, row in admission.inventory_extensions.items()},
        extension_validators,
    )
    require(records == admission.inventory_extensions, "inventory extension validation changed")


def admit(
    admission: Admission,
    inventory: object,
    approved_lock: object,
    findings: object,
    *,
    extension_validators: Mapping[str, ExtensionValidator] | None = None,
) -> Admission:
    """Check protected inventory, independently approved definitions and current findings.

    Namespaced extensions are mandatory exactly when independently registered by
    the protected controller. Unknown, missing or stale extensions block admission.
    """
    core, approved = _validated_inventory(admission, inventory)
    records = _extension_records(core, approved.get("extensions", {}), extension_validators)
    digests = {name: row.digest for name, row in records.items()}
    require(
        approved_lock == contract_lock(core, extension_digests=digests),
        "definitions differ from approved lock",
    )
    open_findings = versioned(findings, ("open",))
    require(open_findings["open"] == [], "open semantic findings block admission")
    return replace(core, inventory_extensions=records) if records else core


def approved_native_oracle(admission: Admission, name: str) -> str:
    """Derive the exact paired native case oracle identity from the admitted files."""
    proof = admission.proofs[name]
    return outcome_digest(
        {
            "selector": proof["selector"].split("[", 1)[0],
            "assertion": proof["assertions"][0],
            "files": admission.proof_inputs[name],
        },
        "native-assertion",
    )


def plan_jobs(
    admission: Admission, phase: str, candidate: object, environment: object
) -> Declaration:
    """List the proof jobs one decision phase runs, with their definition digests."""
    require(not admission.missing_selectors, "unresolved native definitions")
    require(phase in admission.phases, f"unknown phase {phase}")
    prose(candidate)
    prose(environment)
    jobs = {}
    for contract in admission.operations.values():
        for clause in contract["clauses"]:
            for item in clause["proofs"][phase]:
                jobs[item["proof"]] = admission.proofs[item["proof"]]
            for item in clause["negative"]:
                proof = admission.proofs[item["proof"]]
                if proof["decision"] == phase:
                    jobs[item["proof"]] = proof
    return {
        "version": 1,
        "candidate": candidate,
        "environment": environment,
        "decision": phase,
        "jobs": {
            key: {"definition": admission.definition_digests[key], **value}
            for key, value in sorted(jobs.items())
        },
    }
