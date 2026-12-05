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
    pytest_worker_runner,
)
from delivery_assurance.platform.arguments import add_limits, nonblank, positive_int
from delivery_assurance.platform.documents import GateError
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


def test_run_cli_main(argv: list[str]) -> int:
    if argv[:1] == ["init"]:
        return init_main(argv[1:])
    parser = argparse.ArgumentParser(
        prog="delivery-assurance pytest-evidence", description=__doc__, allow_abbrev=False
    )
    parser.add_argument("--root", type=Path, required=True, help="protected test harness checkout")
    parser.add_argument("--runner", type=Path, required=True, help="protected runner specification")
    parser.add_argument("--artifact", type=Path, required=True, help="release artifact file")
    parser.add_argument("--candidate", type=nonblank, required=True)
    parser.add_argument("--environment", type=nonblank, required=True)
    parser.add_argument("--criterion", required=True)
    parser.add_argument("--test", required=True, help="exact pytest node ID")
    parser.add_argument("--config", type=Path, help="criteria discovery JSON used at generation")
    parser.add_argument("--output", type=Path, required=True, help="protected evidence directory")
    parser.add_argument("--provenance", type=Path, help="protected source-to-artifact receipt")
    add_limits(parser, "pytest run")
    args = parser.parse_args(argv)
    try:
        runner = Runner.load(args.runner)
        run = EvidenceRun(
            args.root.resolve(),
            TestSelection(args.criterion, args.test),
            args.artifact.resolve(),
            args.candidate,
            args.environment,
            args.output.resolve(),
            args.timeout,
            args.provenance,
            criteria_config(args.root, args.config),
        )
        directory = produce(run, runner, pytest_worker_runner(Deadline(args.deadline)))
    except (GateError, ConfigurationError, OSError) as error:
        print(f"delivery-assurance pytest-evidence: {error}", file=sys.stderr)
        return 2
    print(directory)  # Callers use the fresh run directory.
    return 0
