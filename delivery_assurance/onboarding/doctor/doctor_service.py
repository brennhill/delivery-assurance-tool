"""Diagnose a setup before the first gate run. Every check reads; none writes to the setup."""

import shlex
import tempfile
from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Protocol

from delivery_assurance.evidence.fingerprint.fingerprint_service import (
    check_fingerprints,
    load_inputs,
)
from delivery_assurance.evidence.test_run.test_run_service import EVIDENCE_DIR, Runner
from delivery_assurance.gating.policy.policy_domain import required_evaluations
from delivery_assurance.onboarding.doctor.doctor_domain import (
    GRAPH_FILE,
    INSTALL_FIX,
    VALIDATOR_GROUP,
    CheckResult,
    is_item_path,
    launcher_interpreter,
    missing_items,
    missing_validators,
    ok,
    problem,
)
from delivery_assurance.onboarding.doctor.gateways.trudag_probe import TruDagProbe
from delivery_assurance.platform.arguments import resolve_executable
from delivery_assurance.platform.documents import RESULTS_FILE, GateError
from delivery_assurance.platform.git import GitCli

DOCTOR_TIMEOUT_SECONDS = 30
LAUNCHER_HEAD_BYTES = 4096
ENVIRONMENT_PREFIX = "DELIVERY_ASSURANCE_"


class ToolProbe(Protocol):
    """What the doctor asks of TruDAG and the interpreter that runs it."""

    def version(self, executable: str) -> str: ...

    def entry_points(self, interpreter: tuple[str, ...], group: str) -> dict[str, str]: ...


class WorkspaceRepository(Protocol):
    """Read-only Git queries about the TSF workspace checkout."""

    def toplevel(self, workspace: Path, log_dir: Path) -> Path: ...

    def head_commit(self, workspace: Path, log_dir: Path) -> str: ...

    def uncommitted_paths(self, workspace: Path, log_dir: Path) -> list[str]: ...


def trudag_probe() -> ToolProbe:
    return TruDagProbe(DOCTOR_TIMEOUT_SECONDS)


def workspace_repository() -> WorkspaceRepository:
    return GitCli(DOCTOR_TIMEOUT_SECONDS)


@dataclass(frozen=True)
class DoctorRequest:
    workspace: Path
    policy: Path
    decision: str
    trudag: str = "trudag"
    inputs: Path | None = None
    runner: Path | None = None
    runner_digest: str | None = None
    environment: Mapping[str, str] = field(default_factory=dict)


def check_trudag(probe: ToolProbe, name: str) -> tuple[CheckResult, str | None]:
    """Resolve the trudag executable and run ``--version``; return the result and its path."""
    try:
        executable = resolve_executable(name)
    except GateError as error:
        return problem("trudag", str(error), "install trudag or pass --trudag PATH"), None
    try:
        version = probe.version(executable)
    except GateError as error:
        fix = f"check that {executable} is the TruDAG executable and that it runs"
        return problem("trudag", str(error), fix), executable
    return ok("trudag", f"{executable} ({version})"), executable


def _launcher_head(executable: str) -> str | None:
    try:
        with Path(executable).open("rb") as stream:
            return stream.read(LAUNCHER_HEAD_BYTES).decode("utf-8")
    except (OSError, UnicodeDecodeError):
        return None


def check_validator_plugin(probe: ToolProbe, executable: str) -> CheckResult:
    """Ask the interpreter in trudag's shebang whether it sees this tool's validator."""
    head = _launcher_head(executable)
    interpreter = None if head is None else launcher_interpreter(head)
    if interpreter is None:
        detail = f"could not read an interpreter from the first line of {executable}"
        return problem("validator", detail, INSTALL_FIX)
    try:
        listed = probe.entry_points(interpreter, VALIDATOR_GROUP)
    except GateError as error:
        return problem("validator", f"could not list validator plugins: {error}", INSTALL_FIX)
    command = " ".join(interpreter)
    missing = missing_validators(listed)
    if missing:
        names = ", ".join(missing)
        detail = f"{command} does not list the {names} {VALIDATOR_GROUP} entry point(s)"
        return problem("validator", detail, INSTALL_FIX)
    return ok("validator", f"{command} sees the delivery-assurance validators")


def check_workspace(workspace: Path) -> CheckResult:
    quoted = shlex.quote(str(workspace))
    init = f"(cd {quoted} && git init -q && trudag init)"
    if not workspace.is_dir():
        return problem(
            "workspace", f"{workspace} is not a directory", f"mkdir -p {quoted} && {init}"
        )
    if not (workspace / GRAPH_FILE).is_file():
        return problem("workspace", f"{workspace} has no {GRAPH_FILE}", f"run {init}")
    return ok("workspace", f"{workspace} holds a TruDAG graph")


def check_workspace_commit(
    repository: WorkspaceRepository, workspace: Path, log_dir: Path
) -> CheckResult:
    """Require a Git checkout with a HEAD commit and no uncommitted item changes."""
    try:
        repository.toplevel(workspace, log_dir)
    except GateError:
        return problem(
            "workspace-git",
            f"{workspace} is not inside a Git repository",
            f"run (cd {shlex.quote(str(workspace))} && git init -q) and commit the graph",
        )
    try:
        head = repository.head_commit(workspace, log_dir)
    except GateError:
        return problem(
            "workspace-git",
            f"the repository holding {workspace} has no commit",
            f"commit the graph: (cd {shlex.quote(str(workspace))} && git add -A && git commit)",
        )
    try:
        changed = [
            path for path in repository.uncommitted_paths(workspace, log_dir) if is_item_path(path)
        ]
    except GateError as error:
        return problem("workspace-git", str(error), f"repair the Git checkout at {workspace}")
    if changed:
        return problem(
            "workspace-git",
            f"uncommitted item changes: {', '.join(sorted(changed))}",
            "commit them; trudag score reads committed items",
        )
    return ok("workspace-git", f"items are committed at {head}")


def _policy_fix(request: DoctorRequest) -> str:
    return (
        f"make decisions.{request.decision} in {request.policy} list its required evaluations; "
        f"'criteria --emit-tsf {request.workspace} --from-test' prints an entry to add"
    )


def check_policy(request: DoctorRequest) -> CheckResult:
    try:
        required = required_evaluations(request.policy, request.decision)
    except GateError as error:
        return problem("policy", str(error), _policy_fix(request))
    return ok("policy", f"decision {request.decision} requires {len(required)} evaluation(s)")


def check_items(request: DoctorRequest) -> CheckResult | None:
    """Require an item file per required evaluation; None when the policy cannot be read."""
    try:
        required = required_evaluations(request.policy, request.decision)
    except GateError:
        return None
    present = {path.stem for path in request.workspace.glob("*.md")}
    missing = missing_items(required, present)
    if missing:
        return problem(
            "items",
            f"no item file in {request.workspace} for {', '.join(missing)}",
            f"register them with 'criteria --emit-tsf {request.workspace} --from-test' "
            "and commit the workspace",
        )
    return ok("items", f"every required evaluation has an item in {request.workspace}")


def check_environment(environment: Mapping[str, str]) -> CheckResult:
    names = {EVIDENCE_DIR} | {
        key for key in environment if key.startswith(ENVIRONMENT_PREFIX) and key.endswith("_DIR")
    }
    details, fixes = [], []
    for name in sorted(names & set(environment)):
        if not environment[name] or not Path(environment[name]).is_dir():
            details.append(f"{name} points at missing directory {environment[name]!r}")
            fixes.append(f"point {name} at an existing evidence directory or unset it")
    if RESULTS_FILE in environment:
        details.append(f"{RESULTS_FILE} is preset")
        fixes.append(f"unset {RESULTS_FILE}; the gate gives each validator a fresh results file")
    if details:
        return problem("environment", "; ".join(details), "; ".join(fixes))
    return ok(
        "environment", "evidence variables point at directories and no results file is preset"
    )


def check_fingerprints_current(policy: Path, inputs: Path) -> CheckResult:
    try:
        report = check_fingerprints(policy, load_inputs(inputs))
    except GateError as error:
        return problem("fingerprints", str(error), f"correct {inputs} or {policy}")
    if report.stale:
        stale = ", ".join(
            f"{entry.decision}/{entry.evaluation} {entry.field}" for entry in report.stale
        )
        return problem(
            "fingerprints",
            f"stale: {stale}",
            f"run 'delivery-assurance fingerprints --policy {policy} --inputs {inputs} --write' "
            "and review the change",
        )
    return ok("fingerprints", f"every declared input in {inputs} matches {policy}")


def check_runner(runner: Path, expected_digest: str | None) -> CheckResult:
    try:
        loaded = Runner.load(runner)
    except (GateError, OSError) as error:
        return problem(
            "runner",
            f"could not load {runner}: {error}",
            "re-create it with 'delivery-assurance pytest-evidence init' in the verification "
            "environment",
        )
    if expected_digest is not None and loaded.specification_digest != expected_digest:
        return problem(
            "runner",
            f"{runner} has digest {loaded.specification_digest}, not {expected_digest}",
            "pass the digest 'pytest-evidence init' printed, or approve the runner again",
        )
    return ok("runner", f"{runner} loads with digest {loaded.specification_digest}")


def diagnose(
    request: DoctorRequest, probe: ToolProbe, repository: WorkspaceRepository
) -> list[CheckResult]:
    """Run every applicable check in order; a check whose prerequisite failed is skipped."""
    trudag, executable = check_trudag(probe, request.trudag)
    results = [trudag]
    if executable is not None:
        results.append(check_validator_plugin(probe, executable))
    results.append(check_workspace(request.workspace))
    if request.workspace.is_dir():
        with tempfile.TemporaryDirectory(prefix="delivery-assurance-doctor-") as logs:
            results.append(check_workspace_commit(repository, request.workspace, Path(logs)))
    results.append(check_policy(request))
    items = check_items(request)
    if items is not None:
        results.append(items)
    results.append(check_environment(request.environment))
    if request.inputs is not None:
        results.append(check_fingerprints_current(request.policy, request.inputs))
    if request.runner is not None:
        results.append(check_runner(request.runner, request.runner_digest))
    return results
