"""Prepare and run a synthetic example with the real trudag CLI."""

import argparse
import hashlib
import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
IDENT = "EVAL-001"
CLAIM = "CLAIM-001"
CANDIDATE = "demo-build-1701"
ENVIRONMENT = "demo-runner-image-v1"


def run(workspace: Path, *command: str) -> None:
    subprocess.run(command, cwd=workspace, check=True)


def fingerprint(workspace: Path) -> str:
    inputs = {
        name: hashlib.sha256((workspace / name).read_bytes()).hexdigest()
        for name in ("check-definition.txt", f"{IDENT}.md", ".dotstop_extensions/validators.py")
    }
    encoded = json.dumps(inputs, sort_keys=True, separators=(",", ":")).encode()
    return "sha256:" + hashlib.sha256(encoded).hexdigest()


def setup(workspace: Path, trudag: str) -> None:
    shutil.copytree(
        ROOT / "examples" / "tsf", workspace, ignore=shutil.ignore_patterns("__pycache__")
    )
    run(workspace, "git", "init", "-q", "-b", "main")
    run(workspace, trudag, "init")
    for ident in (CLAIM, IDENT):
        run(workspace, trudag, "manage", "add-item", f"{ident}.md")
    run(workspace, trudag, "manage", "set-item", CLAIM, IDENT)
    run(workspace, trudag, "manage", "create-link", CLAIM, IDENT)
    commit(workspace)


def commit(workspace: Path) -> None:
    run(
        workspace,
        "git",
        "add",
        "--",
        ".dotstop.dot",
        "*.md",
        "check-definition.txt",
        ".dotstop_extensions/validators.py",
    )
    run(
        workspace,
        "git",
        "-c",
        "user.name=Demo",
        "-c",
        "user.email=demo@example.invalid",
        "-c",
        "commit.gpgsign=false",
        "commit",
        "-qm",
        "Record assurance graph",
    )


def write_policy(path: Path, current_fingerprint: str) -> None:
    policy = {"version": 1, "decisions": {"merge": {IDENT: current_fingerprint}}}
    path.write_text(json.dumps(policy, indent=2) + "\n", encoding="utf-8")


def write_receipt(workspace: Path, outcome: str, current_fingerprint: str) -> None:
    receipt = {
        "id": IDENT,
        "candidate": CANDIDATE,
        "fingerprint": current_fingerprint,
        "environment": ENVIRONMENT,
        "outcome": outcome,
        "evidence": "artifact://demo/readiness-report.json",
    }
    (workspace / "verified-receipt.json").write_text(json.dumps(receipt) + "\n", encoding="utf-8")


def gate_command(workspace: Path, policy: Path, log_dir: Path, trudag: str) -> list[str]:
    return [
        sys.executable,
        "-m",
        "delivery_assurance",
        "--workspace",
        str(workspace),
        "--policy",
        str(policy),
        "--decision",
        "merge",
        "--candidate",
        CANDIDATE,
        "--environment",
        ENVIRONMENT,
        "--log-dir",
        str(log_dir),
        "--trudag",
        trudag,
    ]


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("directory", type=Path, help="new directory for the demo and its logs")
    parser.add_argument("--trudag", default="trudag")
    parser.add_argument(
        "--outcome", choices=("pass", "fail", "skipped", "incomplete"), default="pass"
    )
    args = parser.parse_args()
    trudag = shutil.which(args.trudag)
    if trudag is None:
        parser.error("trudag is required")
    trudag = str(Path(trudag).absolute())
    args.directory.mkdir()
    workspace = args.directory / "tsf"
    setup(workspace, trudag)
    policy = args.directory / "policy.json"
    current_fingerprint = fingerprint(workspace)
    write_policy(policy, current_fingerprint)
    write_receipt(workspace, args.outcome, current_fingerprint)
    command = gate_command(workspace, policy, args.directory / "logs", trudag)
    environment = {
        **os.environ,
        "PYTHONPATH": os.pathsep.join(filter(None, [str(ROOT), os.environ.get("PYTHONPATH")])),
    }
    return subprocess.run(command, check=False, env=environment).returncode


if __name__ == "__main__":
    sys.exit(main())
