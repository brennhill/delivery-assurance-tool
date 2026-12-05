"""Refresh one gated criterion after its test changed, and print what needs review."""

import argparse
import sys
from pathlib import Path

from delivery_assurance.evidence.test_run.test_run_service import review_harness
from delivery_assurance.platform.documents import GateError
from delivery_assurance.traceability.criterion.criterion_service import (
    ConfigurationError,
    criteria_config,
    scan,
)
from delivery_assurance.traceability.graph.graph_domain import GraphCommandError
from delivery_assurance.traceability.graph.graph_service import (
    RefreshRequest,
    RefreshResult,
    refresh_criterion,
    trudag_graph,
)


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="delivery-assurance refresh",
        description=(
            "Re-emit a criterion's pytest evaluation after its test changed. Print the trudag "
            "review commands, the policy delta and, with --runner, whether the runner needs "
            "re-approval. Exit 0 when nothing changed, 1 when something needs review."
        ),
        allow_abbrev=False,
    )
    parser.add_argument("criterion", metavar="CRITERION", help="active criterion ID")
    parser.add_argument("--root", type=Path, default=Path(), help="repository root (default .)")
    parser.add_argument("--workspace", type=Path, required=True, help="initialized TruDAG graph")
    parser.add_argument("--policy", type=Path, required=True, help="version 1 decision policy")
    parser.add_argument("--decision", required=True, help="policy decision holding the entry")
    parser.add_argument(
        "--test", help="exact pytest node ID (default: the criterion's only linked test)"
    )
    parser.add_argument("--config", type=Path, help="criteria discovery JSON used at generation")
    parser.add_argument("--trudag", default="trudag", help="trusted TruDAG executable")
    parser.add_argument("--runner", type=Path, help="protected runner specification to compare")
    parser.add_argument(
        "--write", action="store_true", help="update the policy entry (default: preview only)"
    )
    return parser


def _print_result(result: RefreshResult) -> None:
    print(f"# test {result.test}")
    for command in result.review_commands:
        print(command)
    if not result.review_commands:
        print("# graph items unchanged")
    old = result.old_fingerprint or "absent"
    if not result.is_policy_changed:
        print(f"# policy {result.leaf} fingerprint unchanged: {old}")
        return
    action = "written" if result.is_policy_written else "preview, rerun with --write"
    print(f"# policy {result.leaf} fingerprint {old} -> {result.new_fingerprint} ({action})")


def _runner_needs_approval(runner: Path, root: Path, test_path: str) -> bool:
    review = review_harness(runner, root, test_path)
    if not review.is_input:
        print(f"# runner: {test_path} is not an approved harness input; add it with --harness")
    if review.is_changed:
        print("# runner: the harness digest changed; re-approve it with pytest-evidence init")
    if review.is_input and not review.is_changed:
        print("# runner: harness unchanged")
    return not review.is_input or review.is_changed


def graph_cli_main(argv: list[str]) -> int:
    args = _parser().parse_args(argv)
    root = args.root.resolve()
    try:
        config = criteria_config(root, args.config)
        request = RefreshRequest(
            args.criterion, args.test, args.policy, args.decision, is_write=args.write
        )
        graph = trudag_graph(args.trudag, args.workspace.resolve())
        result = refresh_criterion(config, scan(config), request, graph)
        _print_result(result)
        needs_runner = args.runner is not None and _runner_needs_approval(
            args.runner, root, result.test_path
        )
    except (ConfigurationError, GraphCommandError, GateError, OSError) as error:
        print(f"delivery-assurance refresh: {error}", file=sys.stderr)
        return 2
    return 1 if result.has_changes or needs_runner else 0
