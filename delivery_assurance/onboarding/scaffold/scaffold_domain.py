"""The starting documents of a first gated guarantee and the commands that follow them."""

import json
import shlex
from dataclasses import dataclass

POLICY_FILE = "policy.json"
INPUTS_FILE = "inputs.json"
CRITERIA_FILE = "criteria.json"
PLAN_FILE = "plan.json"
RUNNER_FILE = "runner.json"
WORKSPACE_DIR = "tsf"


def starting_policy(decision: str) -> dict[str, object]:
    """Return a version 1 policy whose decision lists no evaluations yet.

    The gate refuses a decision without evaluations, so the policy stays blocking until the
    first registered evaluation is added; the criteria generator and ``fingerprints`` accept it.
    """
    return {"version": 1, "decisions": {decision: {}}}


def inputs_manifest(root_from_directory: str) -> dict[str, object]:
    """Return an inputs manifest with no evaluations, rooted at the repository."""
    return {"version": 1, "root": root_from_directory, "evaluations": {}}


def system_plan(name: str, paths: tuple[str, ...], decision: str) -> dict[str, object]:
    """Return a one-system plan whose files sit beside it in the scaffold directory."""
    return {
        "version": 1,
        "systems": {
            name: {
                "workspace": WORKSPACE_DIR,
                "policy": POLICY_FILE,
                "decision": decision,
                "paths": list(paths),
                "depends_on": [],
                "inputs": INPUTS_FILE,
            }
        },
        "global_paths": [],
    }


def render_document(data: object) -> str:
    return json.dumps(data, indent=2) + "\n"


@dataclass(frozen=True)
class NextStepPaths:
    """Paths as the next commands spell them: from the current directory, except ``config``."""

    root: str
    config: str
    """Criteria configuration, relative to ``root`` as ``criteria --config`` expects."""
    workspace: str
    policy: str
    inputs: str
    runner: str
    decision: str
    plan: str | None = None
    system: str | None = None


def next_steps(paths: NextStepPaths) -> list[str]:
    """Return the shell lines that take a scaffold to its first gate run; prose lines are comments."""
    q = shlex.quote
    criteria = f"delivery-assurance criteria --root {q(paths.root)} --config {q(paths.config)}"
    workspace, policy, runner = q(paths.workspace), q(paths.policy), q(paths.runner)
    register = f'--emit-tsf {workspace} --from-test "$CRITERION" "$TEST"'
    approve = f'--output {runner} --config pytest.ini --harness "$HARNESS"'
    doctor = f"--workspace {workspace} --policy {policy} --decision {q(paths.decision)}"
    lines = [
        "# Set CRITERION to a success criterion ID, TEST to the pytest node ID that proves it,",
        "# and HARNESS to the test file (add a --harness for each fixture and helper it uses).",
        f"mkdir -p {workspace} && (cd {workspace} && git init -q && trudag init)",
        f"{criteria} --write-lock",
        f"{criteria} {register} --decision {q(paths.decision)}",
        f"# Add the printed entry under decisions.{paths.decision} in {paths.policy}.",
        "# The gate refuses that decision while it lists no evaluations.",
        f'(cd {workspace} && git add -A && git commit -qm "Register $CRITERION")',
        f"delivery-assurance pytest-evidence init --root {q(paths.root)} {approve}",
        f"delivery-assurance doctor {doctor} --inputs {q(paths.inputs)} --runner {runner}",
    ]
    if paths.plan is not None and paths.system is not None:
        system = f"--plan {q(paths.plan)} --system {q(paths.system)}"
        lines.append(f"# Gate the system with: delivery-assurance systems {system} and CI options.")
    return lines
