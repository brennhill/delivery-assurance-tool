"""Select and verify independently rooted TSF graphs for an application."""

import argparse
import json
import os
import re
import subprocess
import tempfile
from collections import defaultdict, deque
from dataclasses import dataclass, field
from graphlib import CycleError, TopologicalSorter
from pathlib import Path, PurePosixPath
from typing import TypedDict, cast

from delivery_assurance import (
    GATE,
    INCOMPLETE,
    SYSTEM_ASSUMPTION_PREFIX,
    EvaluationRequirement,
    GateError,
    GateParser,
    matches,
    nonblank,
    positive_int,
    publish_text,
    read_json,
    report,
    required_evaluations,
    sha256_digest,
    verify,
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


def git_output(workspace: Path, timeout: int, *command: str) -> bytes:
    try:
        # Git is resolved from the trusted runner PATH.
        return subprocess.run(  # noqa: S603
            ["git", "-C", str(workspace), *command],  # noqa: S607
            capture_output=True,
            stdin=subprocess.DEVNULL,
            timeout=timeout,
            check=True,
        ).stdout
    except (OSError, subprocess.SubprocessError) as exc:
        detail = (
            os.fsdecode(exc.stderr).strip()
            if isinstance(exc, subprocess.CalledProcessError)
            else ""
        )
        raise GateError(
            f"could not run git {command[0]} in {str(workspace)!r}"
            + (f" ({detail})" if detail else "")
        ) from None


def changed_paths(repo: Path, base: str, candidate: str, timeout: int) -> list[str]:
    if not matches(COMMIT, base) or not matches(COMMIT, candidate):
        raise GateError("affected mode requires full Git commit IDs for --base and --candidate")
    paths = git_output(
        repo,
        timeout,
        "diff",
        "--name-only",
        "-z",
        "--no-renames",
        "--no-relative",
        "--no-ext-diff",
        "--no-textconv",
        "--ignore-submodules=none",
        f"{base}^{{commit}}",
        f"{candidate}^{{commit}}",
        "--",
    )
    return [os.fsdecode(path) for path in paths.split(b"\0") if path]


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


def main(argv: list[str] | None = None) -> int:
    parser = GateParser(prog="delivery-assurance systems", description=__doc__, allow_abbrev=False)
    parser.add_argument(
        "--plan", required=True, type=Path, help="trusted application system plan JSON"
    )
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--all", action="store_true", help="verify every system")
    mode.add_argument(
        "--system", action="append", help="verify an explicit system, repeat to select several"
    )
    mode.add_argument("--base", help="verify systems affected since this full Git commit ID")
    parser.add_argument("--repo", type=Path, help="Git source repository for affected mode")
    parser.add_argument(
        "--candidate", required=True, type=nonblank, help="expected candidate identity"
    )
    parser.add_argument("--artifact-digest", type=sha256_digest, help="expected release artifact")
    parser.add_argument("--runner-digest", type=sha256_digest, help="expected runner spec digest")
    parser.add_argument(
        "--environment", required=True, type=nonblank, help="expected verification environment"
    )
    parser.add_argument(
        "--log-dir", required=True, type=Path, help="parent directory for run evidence"
    )
    parser.add_argument("--trudag", default="trudag", help="trusted trudag executable")
    parser.add_argument("--timeout", default=300, type=positive_int, help="seconds per command")
    args = parser.parse_args(argv)
    try:
        systems, global_paths = load_plan(args.plan)
        if (args.base is None) != (args.repo is None):
            raise GateError("--base and --repo must be supplied together for affected mode")
        changes = []
        if args.base is not None:
            changes = changed_paths(args.repo, args.base, args.candidate, args.timeout)
            selected, reason = affected(systems, global_paths, changes)
        elif args.system:
            unknown = set(args.system) - systems.keys()
            if unknown:
                raise GateError(f"unknown systems {sorted(unknown)}")
            selected, reason = sorted(set(args.system)), "explicit systems"
        else:
            selected, reason = sorted(systems), "all systems"
        plan = verification_plan(systems, selected)
        selected = sorted(plan.selected)
        args.log_dir.mkdir(parents=True, exist_ok=True)
        run_dir = Path(tempfile.mkdtemp(prefix="systems-", dir=args.log_dir))
        publish_text(
            run_dir / "selection.json",
            json.dumps(
                {
                    "candidate": args.candidate,
                    "base": args.base,
                    "environment": args.environment,
                    "reason": reason,
                    "changed_paths": changes,
                    "systems": selected,
                },
                indent=2,
            )
            + "\n",
        )
    except (GateError, OSError, RuntimeError, ValueError) as exc:
        report(GATE, INCOMPLETE, str(exc))
        return INCOMPLETE

    return verify_systems(args, systems, plan, run_dir)


def verify_systems(
    args: argparse.Namespace, systems: dict[str, System], plan: VerificationPlan, run_dir: Path
) -> int:
    failures = set()
    for ident, messages in sorted(plan.findings.items()):
        for message in messages:
            report(f"{ident}/{GATE}", INCOMPLETE, message)
            failures.add(INCOMPLETE)
    for ident in sorted(plan.selected):
        if not plan.policies[ident]:
            continue
        system = systems[ident]
        workspace = system["workspace"]
        try:
            root = git_output(workspace, args.timeout, "rev-parse", "--show-toplevel")
            if Path(os.fsdecode(root.rstrip(b"\n"))).resolve() != workspace:
                raise GateError("system must use an independent TSF Git root")
        except (GateError, OSError, RuntimeError, ValueError) as exc:
            report(f"{ident}/{GATE}", INCOMPLETE, str(exc))
            failures.add(INCOMPLETE)
            continue
        status = verify(
            argparse.Namespace(
                workspace=workspace,
                policy=system["policy"],
                decision=system["decision"],
                candidate=args.candidate,
                artifact_digest=args.artifact_digest,
                runner_digest=args.runner_digest,
                environment=args.environment,
                log_dir=run_dir / ident,
                trudag=args.trudag,
                timeout=args.timeout,
            ),
            system=ident,
            required=plan.policies[ident],
        )
        if status:
            failures.add(status)
    return min(failures, default=0)
