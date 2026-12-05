"""Produce candidate-bound pytest evidence from a protected test harness."""

import argparse
import sys
from pathlib import Path

from delivery_assurance.evidence.test_run.test_run_service import (
    EvidenceRun,
    Runner,
    RunnerInit,
    initialize_runner,
    interpreter_probe,
    produce,
    produce_decision,
    pytest_worker_runner,
)
from delivery_assurance.gating.policy.policy_domain import MAX_RUNS, valid_run_count
from delivery_assurance.platform.arguments import add_limits, nonblank, positive_int, report
from delivery_assurance.platform.documents import INCOMPLETE, GateError
from delivery_assurance.platform.process import Deadline
from delivery_assurance.traceability.criterion.criterion_service import (
    ConfigurationError,
    TestSelection,
    criteria_config,
)


def init_main(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(
        prog="delivery-assurance pytest-evidence init",
        description="Write a protected runner specification for the approved environment.",
        allow_abbrev=False,
    )
    parser.add_argument("--root", type=Path, required=True, help="approved test harness checkout")
    parser.add_argument("--output", type=Path, required=True, help="runner specification to write")
    parser.add_argument("--config", type=Path, required=True, help="approved pytest configuration")
    parser.add_argument(
        "--harness",
        action="append",
        required=True,
        help="checkout-relative test, fixture, plugin or helper path (repeatable)",
    )
    parser.add_argument(
        "--python",
        type=Path,
        default=Path(sys.executable),
        help="approved interpreter with pytest and Delivery Assurance (default: this one)",
    )
    parser.add_argument("--deadline", type=positive_int, help="seconds for both interpreter probes")
    args = parser.parse_args(argv)
    try:
        digest = initialize_runner(
            RunnerInit(
                args.root.resolve(),
                args.output,
                args.python,
                args.config.absolute(),
                tuple(args.harness),
            ),
            interpreter_probe(Deadline(args.deadline)),
        )
    except (GateError, OSError) as error:
        print(f"delivery-assurance pytest-evidence init: {error}", file=sys.stderr)
        return 2
    print(digest)  # Pass this to the gate as --runner-digest after review.
    return 0


def _run_count_argument(value: str) -> int:
    number = int(value)
    if not valid_run_count(number):
        raise argparse.ArgumentTypeError(f"expected a run count from 1 through {MAX_RUNS}")
    return number


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="delivery-assurance pytest-evidence", description=__doc__, allow_abbrev=False
    )
    parser.add_argument("--root", type=Path, required=True, help="protected test harness checkout")
    parser.add_argument("--runner", type=Path, required=True, help="protected runner specification")
    parser.add_argument("--artifact", type=Path, required=True, help="release artifact file")
    parser.add_argument("--candidate", type=nonblank, required=True)
    parser.add_argument("--environment", type=nonblank, required=True)
    parser.add_argument("--criterion", help="criterion ID of the one test to run")
    parser.add_argument("--test", help="exact pytest node ID")
    parser.add_argument(
        "--runs",
        type=_run_count_argument,
        help=f"consecutive runs of the test, 1 through {MAX_RUNS}",
    )
    parser.add_argument(
        "--all",
        action="store_true",
        help="run every pytest evaluation that --decision requires in --policy",
    )
    parser.add_argument("--policy", type=Path, help="trusted policy, with --all")
    parser.add_argument("--decision", type=nonblank, help="decision to produce evidence for")
    parser.add_argument("--config", type=Path, help="criteria discovery JSON used at generation")
    parser.add_argument("--output", type=Path, required=True, help="protected evidence directory")
    parser.add_argument("--provenance", type=Path, help="protected source-to-artifact receipt")
    add_limits(parser, "pytest run")
    return parser


def _check_mode(parser: argparse.ArgumentParser, args: argparse.Namespace) -> None:
    if args.all:
        if args.criterion is not None or args.test is not None or args.runs is not None:
            parser.error(
                "--all takes run counts from the policy, not --criterion, --test or --runs"
            )
        if args.policy is None or args.decision is None:
            parser.error("--all requires --policy and --decision")
    elif args.criterion is None or args.test is None:
        parser.error("select one test with --criterion and --test, or use --all")
    elif args.policy is not None or args.decision is not None:
        parser.error("--policy and --decision select evaluations only with --all")


def _produce_all(run: EvidenceRun, args: argparse.Namespace, runner: Runner) -> int:
    evidence = produce_decision(
        run,
        args.policy.absolute(),
        args.decision,
        runner,
        pytest_worker_runner(Deadline(args.deadline)),
    )
    for directory in evidence.directories:
        print(directory)  # Callers export the shared --output parent to the validator.
    for ident, problem in evidence.problems:
        report(ident, INCOMPLETE, problem)
    return INCOMPLETE if evidence.problems else 0


def test_run_cli_main(argv: list[str]) -> int:
    if argv[:1] == ["init"]:
        return init_main(argv[1:])
    parser = _parser()
    args = parser.parse_args(argv)
    _check_mode(parser, args)
    try:
        runner = Runner.load(args.runner)
        run = EvidenceRun(
            args.root.resolve(),
            TestSelection(args.criterion or "", args.test or ""),
            args.artifact.resolve(),
            args.candidate,
            args.environment,
            args.output.resolve(),
            args.timeout,
            args.provenance,
            criteria_config(args.root, args.config),
            runs=args.runs or 1,
        )
        if args.all:
            return _produce_all(run, args, runner)
        directory = produce(run, runner, pytest_worker_runner(Deadline(args.deadline)))
    except (GateError, ConfigurationError, OSError) as error:
        print(f"delivery-assurance pytest-evidence: {error}", file=sys.stderr)
        return INCOMPLETE
    print(directory)  # Callers use the fresh run directory.
    return 0
