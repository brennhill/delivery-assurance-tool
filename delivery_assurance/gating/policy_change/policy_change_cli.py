"""Classify policy changes against a baseline and require approval for weakening changes."""

import argparse
import json
import sys
import tempfile
from pathlib import Path

from delivery_assurance.evidence.signature.signature_service import message_verifier
from delivery_assurance.gating.policy.policy_domain import render_policy
from delivery_assurance.gating.policy_change.policy_change_service import ChangeKind, diff_policies
from delivery_assurance.platform.arguments import positive_int
from delivery_assurance.platform.documents import GateError, parse_json, publish_text, read_json
from delivery_assurance.platform.git import GitCli

LOCK_LIMIT_BYTES = 16 * 1024 * 1024


LOCK_KEYS = {"policy", "inputs", "plan", "runner"}


def _read_lock(path: Path) -> dict[str, object]:
    if not path.exists():
        return {}
    lock = read_json(path, "policy lock", max_bytes=LOCK_LIMIT_BYTES)
    if (
        not isinstance(lock, dict)
        or lock.get("version") != 1
        or "policy" not in lock
        or not set(lock) - {"version"} <= LOCK_KEYS
    ):
        raise GateError('policy lock must be {"version": 1, "policy": {...}}')
    return lock


def _at_base(args: argparse.Namespace, path: Path) -> object:
    repo = args.repo.resolve()
    try:
        relative = path.resolve().relative_to(repo).as_posix()
    except ValueError:
        raise GateError(f"{path} is not inside {repo}") from None
    with tempfile.TemporaryDirectory(prefix="policy-diff-") as logs:
        content = GitCli(args.timeout).file_at(repo, args.base, relative, Path(logs))
    if content is None:
        return {}
    try:
        return parse_json(content.decode("utf-8"))
    except (ValueError, RecursionError) as error:
        raise GateError(f"invalid JSON in {relative} at {args.base}") from error


def _files(args: argparse.Namespace) -> dict[str, Path]:
    named = {"policy": args.policy, "inputs": args.inputs, "plan": args.plan, "runner": args.runner}
    return {kind: path for kind, path in named.items() if path is not None}


def _baselines(args: argparse.Namespace, files: dict[str, Path]) -> dict[str, object]:
    if args.lock is not None:
        lock = _read_lock(args.lock)
        return {kind: lock.get(kind, {}) for kind in files}
    return {kind: _at_base(args, path) for kind, path in files.items()}


def policy_change_cli_main(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(
        prog="delivery-assurance policy-diff", description=__doc__, allow_abbrev=False
    )
    parser.add_argument("--policy", type=Path, required=True, help="current policy JSON")
    baseline = parser.add_mutually_exclusive_group(required=True)
    baseline.add_argument("--lock", type=Path, help="committed policy lock to compare against")
    baseline.add_argument("--base", help="Git commit whose policy is the baseline (CI)")
    parser.add_argument("--repo", type=Path, help="Git repository for --base")
    parser.add_argument("--inputs", type=Path, help="inputs manifest to compare as well")
    parser.add_argument("--plan", type=Path, help="system plan to compare as well")
    parser.add_argument("--runner", type=Path, help="pytest runner specification to compare")
    parser.add_argument(
        "--write-lock", action="store_true", help="with --lock: record the current policy"
    )
    parser.add_argument("--timeout", type=positive_int, default=60, help="seconds per Git command")
    args = parser.parse_args(argv)
    try:
        if (args.base is None) != (args.repo is None):
            raise GateError("--base and --repo must be supplied together")
        if args.write_lock and args.lock is None:
            raise GateError("--write-lock needs --lock")
        files = _files(args)
        current = {kind: read_json(path, kind) for kind, path in files.items()}
        baselines = _baselines(args, files)
        companions = {kind: (baselines[kind], current[kind]) for kind in files if kind != "policy"}
        diff = diff_policies(
            baselines["policy"],
            current["policy"],
            args.policy.parent,
            companions,
            message_verifier(),
        )
    except (GateError, OSError) as error:
        print(f"delivery-assurance policy-diff: {error}", file=sys.stderr)
        return 2
    unapproved = set(diff.unapproved)
    for item in diff.changes:
        if item.change in unapproved:
            record = json.dumps({"change": item.change, "approver": "", "date": "", "record": ""})
            print(f"weakening {item.change} - needs approval: add {record}", file=sys.stderr)
        elif item.kind is ChangeKind.WEAKENING:
            print(f"weakening {item.change} - approved", file=sys.stderr)
    for problem in diff.invalid_approvals:
        print(f"invalid approval - {problem}", file=sys.stderr)
    if unapproved or diff.invalid_approvals:
        return 1
    if args.write_lock:
        # Keep baselines of files this run did not name, so omitting one never resets it.
        recorded = {**_read_lock(args.lock), **current, "version": 1}
        publish_text(args.lock, render_policy(recorded) + "\n")
    return 0
