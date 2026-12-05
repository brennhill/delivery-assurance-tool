"""Classify policy changes against a baseline and require approval for weakening changes."""

import argparse
import json
import sys
import tempfile
from pathlib import Path

from delivery_assurance.adapters.git import GitCli
from delivery_assurance.cli import positive_int
from delivery_assurance.core import GateError, parse_json, publish_text, read_json
from delivery_assurance.policy import render_policy
from delivery_assurance.policy_diff import ChangeKind, diff_policies

LOCK_LIMIT_BYTES = 16 * 1024 * 1024


def _baseline(args: argparse.Namespace, policy: Path) -> object:
    if args.lock is not None:
        if not args.lock.exists():
            return {}
        lock = read_json(args.lock, "policy lock", max_bytes=LOCK_LIMIT_BYTES)
        if not isinstance(lock, dict) or set(lock) != {"version", "policy"} or lock["version"] != 1:
            raise GateError('policy lock must be {"version": 1, "policy": {...}}')
        return lock["policy"]
    repo = args.repo.resolve()
    try:
        relative = policy.resolve().relative_to(repo).as_posix()
    except ValueError:
        raise GateError(f"{policy} is not inside {repo}") from None
    with tempfile.TemporaryDirectory(prefix="policy-diff-") as logs:
        content = GitCli(args.timeout).file_at(repo, args.base, relative, Path(logs))
    if content is None:
        return {}
    try:
        return parse_json(content.decode("utf-8"))
    except (ValueError, RecursionError) as error:
        raise GateError(f"invalid JSON in {relative} at {args.base}") from error


def main(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(
        prog="delivery-assurance policy-diff", description=__doc__, allow_abbrev=False
    )
    parser.add_argument("--policy", type=Path, required=True, help="current policy JSON")
    baseline = parser.add_mutually_exclusive_group(required=True)
    baseline.add_argument("--lock", type=Path, help="committed policy lock to compare against")
    baseline.add_argument("--base", help="Git commit whose policy is the baseline (CI)")
    parser.add_argument("--repo", type=Path, help="Git repository for --base")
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
        current = read_json(args.policy, "policy")
        diff = diff_policies(_baseline(args, args.policy), current, args.policy.parent)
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
        publish_text(args.lock, render_policy({"version": 1, "policy": current}) + "\n")
    return 0
