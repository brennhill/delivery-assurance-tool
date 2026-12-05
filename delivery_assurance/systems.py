"""Select and verify independently rooted TSF graphs for an application."""

import json
import re
import tempfile
from collections import defaultdict, deque
from dataclasses import dataclass, field
from graphlib import CycleError, TopologicalSorter
from pathlib import Path, PurePosixPath
from typing import Protocol, TypedDict, cast

from delivery_assurance.core import INCOMPLETE, GateError, matches, publish_text, read_json
from delivery_assurance.gate import GATE, Diagnostic, GateRequest, GraphScorer, verify_gate
from delivery_assurance.policy import (
    SYSTEM_ASSUMPTION_PREFIX,
    EvaluationRequirement,
    required_evaluations,
)

SYSTEM_ID = re.compile(r"[a-z][a-z0-9-]*")
COMMIT = re.compile(r"(?:[0-9a-f]{40}|[0-9a-f]{64})")
FIELDS = {"workspace", "policy", "decision", "paths", "depends_on"}


class System(TypedDict):
    workspace: Path
    policy: Path
    decision: str
    paths: list[str]
    depends_on: list[str]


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


def load_plan(path: Path) -> tuple[dict[str, System], list[str]]:
    doc = read_json(path, "system plan")
    if (
        not isinstance(doc, dict)
        or type(doc.get("version")) is not int
        or doc["version"] != 1
        or set(doc) != {"version", "systems", "global_paths"}
    ):
        raise GateError("system plan requires version 1, systems and global_paths")
    systems = doc["systems"]
    if not isinstance(systems, dict) or not systems:
        raise GateError("system plan must declare at least one system")
    locations = set()
    for ident, system in sorted(systems.items()):
        if not matches(SYSTEM_ID, ident) or not isinstance(system, dict) or system.keys() != FIELDS:
            raise GateError(f"invalid system definition {ident!r}")
        if any(
            not isinstance(system[key], str) or not system[key].strip()
            for key in ("workspace", "policy", "decision")
        ):
            raise GateError(f"{ident} requires workspace, policy and decision")
        prefixes(system["paths"], f"{ident}.paths")
        dependencies = system["depends_on"]
        if not isinstance(dependencies, list) or any(
            not matches(SYSTEM_ID, other) or other not in systems for other in dependencies
        ):
            raise GateError(f"{ident} depends_on must list declared systems")
        for key in ("workspace", "policy"):
            system[key] = (path.parent / system[key]).resolve()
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
    return cast("dict[str, System]", systems), prefixes(doc["global_paths"], "global_paths")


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


def verify_systems(
    request: SystemsRequest, source: SourceControl, scorer: GraphScorer
) -> SystemsResult:
    """Select systems, record the selection, and run the gate for each selected graph."""
    try:
        systems, global_paths = load_plan(request.plan)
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
    except (GateError, OSError, RuntimeError, ValueError) as exc:
        return SystemsResult([Diagnostic(GATE, INCOMPLETE, str(exc))])

    diagnostics = [
        Diagnostic(f"{ident}/{GATE}", INCOMPLETE, message)
        for ident, messages in sorted(plan.findings.items())
        for message in messages
    ]
    for ident in selected:
        if not plan.policies[ident]:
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
            continue
        result = verify_gate(
            GateRequest(
                workspace=workspace,
                policy=system["policy"],
                decision=system["decision"],
                candidate=request.candidate,
                environment=request.environment,
                log_dir=system_logs,
                artifact_digest=request.artifact_digest,
                runner_digest=request.runner_digest,
            ),
            scorer,
            plan.policies[ident],
        )
        diagnostics.extend(item.scoped(ident) for item in result.diagnostics)
    return SystemsResult(diagnostics, run_dir, tuple(selected), reason, tuple(changes))
