"""Produce candidate-bound pytest evidence from a protected test harness."""

import argparse
import sys
from pathlib import Path

from delivery_assurance.adapters.fault_workspace import GitPatchWorkspace
from delivery_assurance.adapters.process import Deadline
from delivery_assurance.adapters.pytest_runner import InterpreterProbeCli, PytestWorkerRunner
from delivery_assurance.cli import add_limits, nonblank, positive_int
from delivery_assurance.core import GateError
from delivery_assurance.criteria import ConfigurationError, TestSelection, criteria_config
from delivery_assurance.fault_runs import SensitivityRun, produce_receipts
from delivery_assurance.pytest_evidence import (
    EvidenceRun,
    Runner,
    RunnerInit,
    initialize_runner,
    produce,
)
from delivery_assurance.sensitivity import DETECTED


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
            InterpreterProbeCli(Deadline(args.deadline)),
        )
    except (GateError, OSError) as error:
        print(f"delivery-assurance pytest-evidence init: {error}", file=sys.stderr)
        return 2
    print(digest)  # Pass this to the gate as --runner-digest after review.
    return 0


def sensitivity_main(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(
        prog="delivery-assurance pytest-evidence sensitivity",
        description="Run a required test under each declared fault and write receipts.",
        allow_abbrev=False,
    )
    parser.add_argument("--root", type=Path, required=True, help="approved checkout to copy")
    parser.add_argument("--runner", type=Path, required=True, help="protected runner specification")
    parser.add_argument("--policy", type=Path, required=True, help="trusted policy with faults")
    parser.add_argument("--decision", type=nonblank, required=True)
    parser.add_argument("--evaluation", type=nonblank, required=True, help="evaluation ID")
    parser.add_argument("--test", required=True, help="exact pytest node ID")
    parser.add_argument("--artifact", type=Path, required=True, help="release artifact file")
    parser.add_argument("--output", type=Path, required=True, help="protected receipt directory")
    add_limits(parser, "pytest run")
    args = parser.parse_args(argv)
    deadline = Deadline(args.deadline)
    try:
        directory, outcomes = produce_receipts(
            SensitivityRun(
                args.root.resolve(),
                args.policy.absolute(),
                args.decision,
                args.evaluation,
                args.test,
                args.artifact.resolve(),
                args.output.resolve(),
                args.timeout,
            ),
            Runner.load(args.runner),
            GitPatchWorkspace(deadline),
            PytestWorkerRunner(deadline),
        )
    except (GateError, OSError) as error:
        print(f"delivery-assurance pytest-evidence sensitivity: {error}", file=sys.stderr)
        return 2
    print(directory)  # Pass the parent directory to the gate as --sensitivity-receipts.
    for fault, outcome in sorted(outcomes.items()):
        if outcome != DETECTED:
            print(f"{args.evaluation}/{fault} {outcome}", file=sys.stderr)
    if "undetected" in outcomes.values():
        return 1
    return 2 if any(outcome != DETECTED for outcome in outcomes.values()) else 0


def main(argv: list[str]) -> int:
    if argv[:1] == ["init"]:
        return init_main(argv[1:])
    if argv[:1] == ["sensitivity"]:
        return sensitivity_main(argv[1:])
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
        directory = produce(run, runner, PytestWorkerRunner(Deadline(args.deadline)))
    except (GateError, ConfigurationError, OSError) as error:
        print(f"delivery-assurance pytest-evidence: {error}", file=sys.stderr)
        return 2
    print(directory)  # Callers use the fresh run directory.
    return 0
