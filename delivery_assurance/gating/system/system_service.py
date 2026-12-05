"""Select and verify independently rooted TSF graphs for an application."""

import contextlib
import json
import re
import tempfile
from collections import defaultdict, deque
from dataclasses import dataclass, field
from graphlib import CycleError, TopologicalSorter
from pathlib import Path, PurePosixPath
from typing import Any, NotRequired, Protocol, TypedDict, cast

from delivery_assurance.evidence.fingerprint.fingerprint_service import load_inputs
from delivery_assurance.evidence.signature.signature_domain import (
    AttestationVerifier,
    StatementSigner,
)
from delivery_assurance.gating.attestation.attestation_domain import (
    AttestedEvaluation,
    DecisionRecord,
)
from delivery_assurance.gating.attestation.attestation_service import publish_decision
from delivery_assurance.gating.gate.gate_service import (
    GATE,
    Diagnostic,
    GateRequest,
    GraphScorer,
    gate_summary,
    verify_gate,
)
from delivery_assurance.gating.policy.policy_domain import (
    SYSTEM_ASSUMPTION_PREFIX,
    EvaluationRequirement,
    required_evaluations,
)
from delivery_assurance.gating.summary.summary_service import decision_result, write_summary
from delivery_assurance.platform.digests import file_digest
from delivery_assurance.platform.documents import (
    INCOMPLETE,
    GateError,
    matches,
    publish_text,
    read_json,
)
from delivery_assurance.platform.release import tool_version

SYSTEM_ID = re.compile(r"[a-z][a-z0-9-]*")
COMMIT = re.compile(r"(?:[0-9a-f]{40}|[0-9a-f]{64})")
FIELDS = {"workspace", "policy", "decision", "paths", "depends_on"}
OPTIONAL_FIELDS = {"inputs"}


class System(TypedDict):
    workspace: Path
    policy: Path
    decision: str
    paths: list[str]
    depends_on: list[str]
    inputs: NotRequired[Path]


def prefixes(values: object, label: str) -> list[str]:
    if not isinstance(values, list) or not all(
        isinstance(value, str)
        and value
        and "\\" not in value
        and "\x00" not in value
        and value == PurePosixPath(value).as_posix()
        and not value.startswith("/")
        and value != "."
        and ".." not in value.split("/")
        for value in values
    ):
        raise GateError(f"{label} must list normalized repository-relative path prefixes")
    return values


@dataclass(frozen=True)
class SystemPlan:
    systems: dict[str, System]
    global_paths: list[str]
    require_coverage: bool = False


def _load_system(ident: str, system: object, systems: dict[str, object], base: Path) -> None:
    """Validate one system definition and resolve its paths relative to the plan."""
    if (
        not matches(SYSTEM_ID, ident)
        or not isinstance(system, dict)
        or system.keys() - OPTIONAL_FIELDS != FIELDS
    ):
        raise GateError(f"invalid system definition {ident!r}")
    if any(
        not isinstance(system[key], str) or not system[key].strip()
        for key in ("workspace", "policy", "decision")
    ):
        raise GateError(f"{ident} requires workspace, policy and decision")
    prefixes(system["paths"], f"{ident}.paths")
    _check_references(ident, system, systems)
    for key in ("workspace", "policy", "inputs"):
        if key in system:
            system[key] = (base / system[key]).resolve()


def _check_references(ident: str, system: dict[str, Any], systems: dict[str, object]) -> None:
    """Require declared dependencies and, when present, a named inputs manifest."""
    dependencies = system["depends_on"]
    if not isinstance(dependencies, list) or any(
        not matches(SYSTEM_ID, other) or other not in systems for other in dependencies
    ):
        raise GateError(f"{ident} depends_on must list declared systems")
    if "inputs" in system and (
        not isinstance(system["inputs"], str) or not system["inputs"].strip()
    ):
        raise GateError(f"{ident} inputs must name an inputs manifest")


def load_plan(path: Path) -> SystemPlan:
    doc = read_json(path, "system plan")
    if (
        not isinstance(doc, dict)
        or type(doc.get("version")) is not int
        or doc["version"] != 1
        or set(doc) - {"require_coverage"} != {"version", "systems", "global_paths"}
        or not isinstance(doc.get("require_coverage", False), bool)
    ):
        raise GateError("system plan requires version 1, systems and global_paths")
    systems = doc["systems"]
    if not isinstance(systems, dict) or not systems:
        raise GateError("system plan must declare at least one system")
    locations = set()
    for ident, system in sorted(systems.items()):
        _load_system(ident, system, systems, path.parent)
        if system["workspace"] in locations:
            raise GateError(f"{ident} must use a distinct TSF workspace")
        locations.add(system["workspace"])
    try:
        TopologicalSorter(
            {ident: system["depends_on"] for ident, system in systems.items()}
        ).prepare()
    except CycleError as exc:
        raise GateError(
            "system dependencies must be acyclic: " + " -> ".join(exc.args[1])
        ) from None
    return SystemPlan(
        cast("dict[str, System]", systems),
        prefixes(doc["global_paths"], "global_paths"),
        doc.get("require_coverage", False),
    )


def _under(path: str, prefixes: set[str]) -> bool:
    while path:
        if path in prefixes:
            return True
        path = path.rpartition("/")[0]
    return False


@dataclass(frozen=True)
class CoverageReport:
    """Changed paths without an owning system or outside every required evaluation's inputs."""

    unowned: list[str]
    uncovered: dict[str, list[str]]
    unassessed: list[str]
    """Owning systems that declare no inputs manifest, so their coverage is unknown."""

    def as_json(self) -> dict[str, object]:
        return {
            "unowned": self.unowned,
            "uncovered": self.uncovered,
            "unassessed": self.unassessed,
        }


def covered_paths(system: System, required: set[str], repo: Path) -> set[str]:
    """Repository-relative declared inputs of the evaluations a system's decision requires."""
    manifest = load_inputs(system["inputs"])
    repo = repo.resolve()
    covered = set()
    for ident in required & manifest.evaluations.keys():
        for paths in manifest.evaluations[ident].values():
            for name in paths:
                location = (manifest.root / name).resolve()
                if location.is_relative_to(repo):
                    covered.add(location.relative_to(repo).as_posix())
    return covered


def coverage(
    plan: SystemPlan,
    policies: dict[str, dict[str, EvaluationRequirement]],
    changes: list[str],
    repo: Path,
) -> CoverageReport:
    owners: defaultdict[str, set[str]] = defaultdict(set)
    for ident, system in plan.systems.items():
        for prefix in system["paths"]:
            owners[prefix].add(ident)
    always = set(plan.global_paths)
    unowned, owned_by = [], defaultdict(list)
    for change in changes:
        if _under(change, always):
            continue
        found = {
            owner for prefix, names in owners.items() if _under(change, {prefix}) for owner in names
        }
        if not found:
            unowned.append(change)
        for owner in found:
            owned_by[owner].append(change)
    uncovered: dict[str, list[str]] = {}
    unassessed = []
    for ident in sorted(owned_by):
        system = plan.systems[ident]
        if "inputs" not in system:
            unassessed.append(ident)
            continue
        covered = covered_paths(system, set(policies.get(ident, {})), repo)
        gaps = [change for change in owned_by[ident] if not _under(change, covered)]
        if gaps:
            uncovered[ident] = gaps
    return CoverageReport(unowned, uncovered, unassessed)


def affected(  # noqa: C901
    systems: dict[str, System], global_paths: list[str], changes: list[str]
) -> tuple[list[str], str]:
    owners: defaultdict[str, set[str]] = defaultdict(set)
    for ident, system in systems.items():
        for prefix in system["paths"]:
            owners[prefix].add(ident)
    always = set(global_paths)
    selected = set()
    for source in changes:
        path = source
        found: set[str] = set()
        while path:
            if path in always:
                return sorted(systems), "global path changed"
            found.update(owners.get(path, ()))
            path = path.rpartition("/")[0]
        if not found:
            return sorted(systems), "unmapped path changed"
        selected.update(found)
    if not selected:
        return sorted(systems), "empty diff"
    dependents: defaultdict[str, set[str]] = defaultdict(set)
    for ident, system in systems.items():
        for dependency in system["depends_on"]:
            dependents[dependency].add(ident)
    pending = deque(selected)
    while pending:
        for dependent in dependents[pending.popleft()] - selected:
            selected.add(dependent)
            pending.append(dependent)
    return sorted(selected), "affected systems and their dependents"


@dataclass
class VerificationPlan:
    policies: dict[str, dict[str, EvaluationRequirement]] = field(default_factory=dict)
    findings: dict[str, list[str]] = field(default_factory=lambda: defaultdict(list))
    selected: set[str] = field(default_factory=set)


def load_system_policy(
    plan: VerificationPlan, systems: dict[str, System], ident: str
) -> dict[str, EvaluationRequirement]:
    if ident not in plan.policies:
        system = systems[ident]
        try:
            plan.policies[ident] = required_evaluations(system["policy"], system["decision"])
        except GateError as error:
            plan.findings[ident].append(str(error))
            plan.policies[ident] = {}
    return plan.policies[ident]


def verification_plan(systems: dict[str, System], selected: list[str]) -> VerificationPlan:
    plan = VerificationPlan(selected=set(selected))
    pending = deque(selected)
    while pending:
        consumer = pending.popleft()
        requirements = load_system_policy(plan, systems, consumer)
        assumptions = {
            assumption for item in requirements.values() for assumption in item.assumptions
        }
        for assumption in sorted(assumptions):
            if not assumption.startswith(SYSTEM_ASSUMPTION_PREFIX):
                continue
            producer, _, guarantee = assumption.removeprefix(SYSTEM_ASSUMPTION_PREFIX).partition(
                "/"
            )
            if not guarantee or producer not in systems[consumer]["depends_on"]:
                plan.findings[consumer].append(
                    f"assumption {assumption!r} needs a declared producer"
                )
                continue
            provided = load_system_policy(plan, systems, producer)
            if not any(item.property_ref == guarantee for item in provided.values()):
                plan.findings[consumer].append(
                    f"assumption {assumption!r} lacks a required guarantee"
                )
                continue
            if producer not in plan.selected:
                plan.selected.add(producer)
                pending.append(producer)
    return plan


class SourceControl(Protocol):
    def changed_paths(self, repo: Path, base: str, candidate: str, log_dir: Path) -> list[str]:
        """Return every path changed between two commits, including both sides of a move."""
        ...

    def toplevel(self, workspace: Path, log_dir: Path) -> Path:
        """Return the resolved root of the Git checkout that contains ``workspace``."""
        ...


@dataclass(frozen=True)
class SystemsRequest:
    plan: Path
    candidate: str
    environment: str
    log_dir: Path
    systems: tuple[str, ...] = ()
    """Explicit systems; empty with ``base`` unset means every system."""
    base: str | None = None
    repo: Path | None = None
    artifact_digest: str | None = None
    runner_digest: str | None = None
    sensitivity_receipts: Path | None = None
    """Parent of per-system sensitivity receipt directories."""
    source_root: Path | None = None
    """Checkout that patch faults and generated mutants must match, for every system."""


@dataclass(frozen=True)
class SystemsResult:
    diagnostics: list[Diagnostic]
    run_dir: Path | None = None
    selected: tuple[str, ...] = ()
    reason: str = ""
    changed_paths: tuple[str, ...] = ()

    @property
    def status(self) -> int:
        return min((item.status for item in self.diagnostics), default=0)


def select_systems(
    request: SystemsRequest,
    systems: dict[str, System],
    global_paths: list[str],
    source: SourceControl,
    run_dir: Path,
) -> tuple[list[str], str, list[str]]:
    if (request.base is None) != (request.repo is None):
        raise GateError("--base and --repo must be supplied together for affected mode")
    if request.base is not None and request.repo is not None:
        if not matches(COMMIT, request.base) or not matches(COMMIT, request.candidate):
            raise GateError("affected mode requires full Git commit IDs for --base and --candidate")
        changes = source.changed_paths(request.repo, request.base, request.candidate, run_dir)
        selected, reason = affected(systems, global_paths, changes)
        return selected, reason, changes
    if request.systems:
        unknown = set(request.systems) - systems.keys()
        if unknown:
            raise GateError(f"unknown systems {sorted(unknown)}")
        return sorted(set(request.systems)), "explicit systems", []
    return sorted(systems), "all systems", []


def coverage_diagnostics(report: CoverageReport) -> list[Diagnostic]:
    diagnostics = [
        Diagnostic(GATE, INCOMPLETE, f"changed path {path} has no owning system")
        for path in report.unowned
    ]
    for ident, paths in sorted(report.uncovered.items()):
        diagnostics.extend(
            Diagnostic(
                f"{ident}/{GATE}",
                INCOMPLETE,
                f"changed path {path} is outside every required evaluation's declared inputs",
            )
            for path in paths
        )
    diagnostics.extend(
        Diagnostic(f"{ident}/{GATE}", INCOMPLETE, "declare an inputs manifest to assess coverage")
        for ident in report.unassessed
    )
    return diagnostics


def verify_systems(
    request: SystemsRequest,
    source: SourceControl,
    scorer: GraphScorer,
    attestations: AttestationVerifier | None = None,
    signer: StatementSigner | None = None,
) -> SystemsResult:
    """Select systems, record the selection, and run the gate for each selected graph.

    The run directory gets one summary and one decision statement for the whole run; with
    ``signer`` that statement is signed, and a run that cannot be signed is incomplete.
    """
    try:
        system_plan = load_plan(request.plan)
        systems, global_paths = system_plan.systems, system_plan.global_paths
        request.log_dir.mkdir(parents=True, exist_ok=True)
        run_dir = Path(tempfile.mkdtemp(prefix="systems-", dir=request.log_dir))
        selected, reason, changes = select_systems(request, systems, global_paths, source, run_dir)
        plan = verification_plan(systems, selected)
        selected = sorted(plan.selected)
        publish_text(
            run_dir / "selection.json",
            json.dumps(
                {
                    "candidate": request.candidate,
                    "base": request.base,
                    "environment": request.environment,
                    "reason": reason,
                    "changed_paths": changes,
                    "systems": selected,
                },
                indent=2,
            )
            + "\n",
        )
        report, gaps = _record_coverage(request, system_plan, plan, changes, run_dir)
    except (GateError, OSError, RuntimeError, ValueError) as exc:
        return SystemsResult([Diagnostic(GATE, INCOMPLETE, str(exc))])

    diagnostics = gaps + [
        Diagnostic(f"{ident}/{GATE}", INCOMPLETE, message)
        for ident, messages in sorted(plan.findings.items())
        for message in messages
    ]
    summaries: dict[str, dict[str, Any]] = {}
    for ident in selected:
        if not plan.policies[ident]:
            summaries[ident] = _failed_system(plan.findings.get(ident, []))
            continue
        system = systems[ident]
        workspace = system["workspace"]
        system_logs = run_dir / ident
        try:
            system_logs.mkdir(parents=True, exist_ok=True)
            if source.toplevel(workspace, system_logs) != workspace:
                raise GateError("system must use an independent TSF Git root")
        except (GateError, OSError, RuntimeError, ValueError) as exc:
            diagnostics.append(Diagnostic(f"{ident}/{GATE}", INCOMPLETE, str(exc)))
            summaries[ident] = _failed_system([str(exc)])
            continue
        gate_request = _system_gate_request(request, ident, system, system_logs)
        result = verify_gate(
            gate_request,
            scorer,
            plan.policies[ident],
            attestations,
        )
        diagnostics.extend(item.scoped(ident) for item in result.diagnostics)
        summaries[ident] = gate_summary(gate_request, result)
        summaries[ident]["decision_errors"] = [
            *plan.findings.get(ident, []),
            *summaries[ident]["decision_errors"],
        ]
    outcome = SystemsResult(diagnostics, run_dir, tuple(selected), reason, tuple(changes))
    with contextlib.suppress(OSError):
        write_summary(
            run_dir,
            {
                "decision": "systems",
                "result": decision_result(outcome.status),
                "candidate": request.candidate,
                "environment": request.environment,
                "reason": reason,
                "decision_errors": [d.message for d in diagnostics if d.ident == GATE],
                "systems": summaries,
                "coverage": report.as_json() if report is not None else None,
            },
        )
    problem = publish_decision(run_dir, _systems_record(request, summaries, outcome.status), signer)
    if problem is not None:
        diagnostics.append(Diagnostic(GATE, INCOMPLETE, problem))
    return outcome


def _systems_record(
    request: SystemsRequest, summaries: dict[str, dict[str, Any]], status: int
) -> DecisionRecord:
    try:
        plan_digest: str | None = file_digest(request.plan)
    except OSError:
        plan_digest = None
    return DecisionRecord(
        decision="systems",
        candidate=request.candidate,
        exit_status=status,
        tool_version=tool_version(),
        policy_digest=plan_digest,
        environment=request.environment,
        evaluations=tuple(
            AttestedEvaluation(f"{name}/{item['id']}", item["result"], item["fingerprint"])
            for name, summary in summaries.items()
            for item in summary["evaluations"]
        ),
        policies={name: summary.get("policy_digest") for name, summary in summaries.items()},
    )


def _record_coverage(
    request: SystemsRequest,
    system_plan: SystemPlan,
    plan: VerificationPlan,
    changes: list[str],
    run_dir: Path,
) -> tuple[CoverageReport | None, list[Diagnostic]]:
    """Publish affected-mode coverage and return the gaps that block when coverage is required."""
    if request.base is None or request.repo is None:
        return None, []
    report = coverage(system_plan, plan.policies, changes, request.repo)
    publish_text(run_dir / "coverage.json", json.dumps(report.as_json(), indent=2) + "\n")
    gaps = coverage_diagnostics(report) if system_plan.require_coverage else []
    return report, gaps


def _system_gate_request(
    request: SystemsRequest, ident: str, system: System, system_logs: Path
) -> GateRequest:
    return GateRequest(
        workspace=system["workspace"],
        policy=system["policy"],
        decision=system["decision"],
        candidate=request.candidate,
        environment=request.environment,
        log_dir=system_logs,
        artifact_digest=request.artifact_digest,
        runner_digest=request.runner_digest,
        sensitivity_receipts=None
        if request.sensitivity_receipts is None
        else request.sensitivity_receipts / ident,
        source_root=request.source_root,
    )


def _failed_system(errors: list[str]) -> dict[str, Any]:
    return {"result": "incomplete", "decision_errors": errors, "evaluations": []}
