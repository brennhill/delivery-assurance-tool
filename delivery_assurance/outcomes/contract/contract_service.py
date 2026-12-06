"""Load a protected outcome catalog against the repository it describes, and select from it."""

import hashlib
import tempfile
from collections.abc import Callable, Collection, Mapping
from dataclasses import dataclass, field, replace
from pathlib import Path

from delivery_assurance.gating.system.system_domain import prefixes
from delivery_assurance.gating.system.system_service import COMMIT, System, affected
from delivery_assurance.outcomes.authoritative_observation.authoritative_observation_service import (
    ApprovedCode,
    executable_entrypoint,
)
from delivery_assurance.outcomes.contract.contract_domain import (
    DEFAULT_PHASES,
    Admission,
    ContractScope,
    ExtensionValidator,
    admit,
    contract_definition,
    default_profile,
    profile_definition,
    proof_definition,
)
from delivery_assurance.outcomes.outcome_declaration.outcome_declaration_domain import (
    Declaration,
    ident,
    mapping,
    named,
    outcome_digest,
    require,
    versioned,
)
from delivery_assurance.outcomes.outcome_declaration.outcome_declaration_service import (
    contained,
    read_document,
)
from delivery_assurance.platform.documents import GateError, matches
from delivery_assurance.platform.git import GitCli
from delivery_assurance.traceability.criterion.criterion_service import Report


@dataclass(frozen=True)
class ProtectedExtensionValidator:
    """Measure a project-owned validator's independently approved executable closure."""

    callback: Callable[[object, Admission], Declaration]
    code: ApprovedCode
    digest: str

    @property
    def entrypoint(self) -> str:
        return executable_entrypoint(self.callback)

    def __call__(self, raw: object, core: Admission) -> Declaration:
        self.code.verify(self.digest, self.callback)
        normalized = self.callback(raw, core)
        self.code.verify(self.digest, self.callback)
        return normalized


@dataclass
class _ProofFingerprints:
    missing: list[str] = field(default_factory=list)
    digests: dict[str, str] = field(default_factory=dict)
    inputs: dict[str, dict[str, str]] = field(default_factory=dict)


def _load_proofs(
    path: Path, catalog: Declaration, profile: Declaration, declarations: list[Path]
) -> dict[str, Declaration]:
    proofs: dict[str, Declaration] = {}
    require(
        isinstance(catalog["proof_registries"], list) and catalog["proof_registries"],
        "missing proof registries",
    )
    for location in catalog["proof_registries"]:
        registry_path = contained(path.parent, location)
        declarations.append(registry_path)
        registry = versioned(read_document(registry_path), ("proofs",))
        for key, value in named(registry["proofs"]).items():
            require(key not in proofs, f"duplicate proof {key}")
            proofs[key] = proof_definition(value, profile)
    return proofs


def _fingerprint_proof(
    key: str, definition: Declaration, root: Path, report: Report, result: _ProofFingerprints
) -> None:
    """Digest a proof's declaration, its input files and the checks that declare its selector."""
    selector = definition["selector"]
    inputs = {}
    for file in definition["definition_files"]:
        target = contained(root, file)
        if not target.is_file():
            result.missing.append(f"{key}: {file}")
        else:
            inputs[file] = hashlib.sha256(target.read_bytes()).hexdigest()
    checks = {}
    for criterion in definition["criteria"]:
        native = any(link.test == selector.split("[", 1)[0] for link in report.tests_for(criterion))
        declared = [check for check in report.checks_for(criterion) if check.id == selector]
        if native:
            require(
                selector.split("::", 1)[0] in definition["definition_files"],
                f"{key}: selector file not declared as proof input",
            )
        for check in declared:
            checks[check.id] = check.declaration()
        if not native and not declared:
            result.missing.append(f"{key}: {criterion}: {selector}")
    result.inputs[key] = inputs
    result.digests[key] = outcome_digest(
        {"declaration": definition, "inputs": inputs, "checks": checks}, "proof"
    )


def _operation_anchors(operation: str, entry: Declaration, root: Path) -> tuple[str, ...]:
    require(
        isinstance(entry["anchors"], list) and entry["anchors"], f"{operation}: missing anchors"
    )
    prefixes(entry["anchors"], f"{operation} anchors")
    for anchor in entry["anchors"]:
        contained(root, anchor)
    require(len(set(entry["anchors"])) == len(entry["anchors"]), "duplicate operation anchor")
    return tuple(sorted(entry["anchors"]))


def _relative(path: Path, root: Path) -> str | None:
    resolved_root = root.resolve()
    return (
        path.relative_to(resolved_root).as_posix() if path.is_relative_to(resolved_root) else None
    )


def _active_criteria(report: Report) -> frozenset[str]:
    return frozenset(
        key
        for key, criterion in report.criteria.items()
        if criterion.pending is None and criterion.decision is None
    )


def load_catalog(  # noqa: PLR0913 — the documented catalog loading interface.
    path: Path,
    root: Path,
    report: Report,
    phases: Collection[str] = DEFAULT_PHASES,
    *,
    planning: bool = False,
    approved_profile: object = None,
) -> Admission:
    """Admit a catalog's contracts and proofs; planning tolerates unresolved native definitions."""
    catalog = versioned(
        read_document(path), ("profile", "operations", "proof_registries", "exclusions")
    )
    profile = profile_definition(
        approved_profile if approved_profile is not None else default_profile(phases)
    )
    require(catalog["profile"] == profile["id"], "unapproved/unsupported profile")
    approved_phases: tuple[str, ...] = profile["phases"]
    require(catalog["exclusions"] == [], "exclusions require protected approval integration")
    declarations = [path.resolve()]
    proofs = _load_proofs(path, catalog, profile, declarations)
    fingerprints = _ProofFingerprints()
    for key, definition in proofs.items():
        _fingerprint_proof(key, definition, root, report, fingerprints)
    require(
        planning or not fingerprints.missing,
        f"unresolved native definitions: {fingerprints.missing}",
    )
    operations = {}
    anchors = {}
    active = _active_criteria(report)
    for operation, entry in named(catalog["operations"]).items():
        mapping(entry, ("system", "contract", "anchors"))
        owner = ident(entry["system"])
        anchors[operation] = _operation_anchors(operation, entry, root)
        contract_path = contained(path.parent, entry["contract"])
        declarations.append(contract_path)
        raw = read_document(contract_path)
        scope = ContractScope(
            operation,
            owner,
            approved_phases,
            proofs,
            active,
            profile,
            _relative(contract_path, root),
        )
        operations[operation] = contract_definition(raw, scope)
    return Admission(
        operations,
        proofs,
        tuple(sorted(fingerprints.missing)),
        fingerprints.digests,
        {key: value.digest for key, value in report.criteria.items()},
        approved_phases,
        outcome_digest(profile, "profile"),
        anchors,
        fingerprints.inputs,
        tuple(sorted({rel for item in declarations if (rel := _relative(item, root)) is not None})),
        active_criteria=active,
        criteria_scan_clean=not report.findings,
        decided_criteria={
            key: criterion.decision
            for key, criterion in report.criteria.items()
            if criterion.decision is not None
        },
    )


CHANGES_TIMEOUT_SECONDS = 60


def outcome_changed_paths(root: Path, base: str, revision: str) -> list[str]:
    """Return the paths changed between two full commit IDs in the repository at ``root``."""
    if not matches(COMMIT, base) or not matches(COMMIT, revision):
        raise GateError("affected mode requires full Git commit IDs for --base and --candidate")
    with tempfile.TemporaryDirectory(prefix="outcome-changes-") as logs:
        return GitCli(CHANGES_TIMEOUT_SECONDS).changed_paths(root, base, revision, Path(logs))


def _touches(path: str, prefix: str) -> bool:
    return path == prefix or path.startswith(prefix + "/")


def _proof_references(contract: Declaration) -> set[str]:
    references = {
        row["proof"]
        for clause in contract["clauses"]
        for phase in clause["proofs"].values()
        for row in phase
    }
    references.update(row["proof"] for clause in contract["clauses"] for row in clause["negative"])
    return references


def select_affected(  # noqa: PLR0913, PLR0917 — protected inputs are checked together.
    admission: Admission,
    inventory: object,
    approved_lock: object,
    findings: object,
    systems: dict[str, System],
    globals_: list[str],
    changes: list[str],
    *,
    extension_validators: Mapping[str, ExtensionValidator] | None = None,
) -> tuple[Admission, str]:
    """Select from fully admitted inventory using the existing system-impact owner.

    Direct operation anchors and declared proof dependencies/definition inputs can
    broaden, never narrow, the system plan's transitive selection.
    """
    admission = admit(
        admission, inventory, approved_lock, findings, extension_validators=extension_validators
    )
    require(
        {contract["owner"] for contract in admission.operations.values()} <= systems.keys(),
        "unknown operation owner in system plan",
    )
    selected, reason = affected(systems, globals_, changes)
    owners = set(selected)
    if set(changes) & set(admission.declaration_paths):
        owners = set(systems)
        reason = "outcome declaration changed"
    operations = {}
    for name, contract in admission.operations.items():
        references = _proof_references(contract)
        dependencies = {
            owner for ref in references for owner in admission.proofs[ref]["dependencies"]
        }
        require(dependencies <= systems.keys(), f"{name}: unknown proof dependency system")
        paths = (
            *admission.anchors[name],
            *(path for ref in references for path in admission.proofs[ref]["definition_files"]),
        )
        if (
            contract["owner"] in owners
            or dependencies & owners
            or any(_touches(change, path) for path in paths for change in changes)
        ):
            operations[name] = contract
    # Empty selection is not a verified outcome. The caller can separately decide
    # whether its ordinary system gate has any enrolled operations to evaluate.
    return replace(
        admission,
        operations=operations,
        anchors={key: admission.anchors[key] for key in operations},
        full_inventory=False,
    ), reason
