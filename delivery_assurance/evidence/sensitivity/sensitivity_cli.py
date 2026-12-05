"""Run a required test under each declared fault and write sensitivity receipts."""

import argparse
import sys
from pathlib import Path

from delivery_assurance.evidence.sensitivity.sensitivity_domain import DETECTED
from delivery_assurance.evidence.sensitivity.sensitivity_service import (
    SensitivityRun,
    git_patch_workspace,
    produce_receipts,
)
from delivery_assurance.evidence.test_run.test_run_service import Runner, pytest_worker_runner
from delivery_assurance.platform.arguments import add_limits, nonblank
from delivery_assurance.platform.documents import GateError
from delivery_assurance.platform.process import Deadline


def sensitivity_cli_main(argv: list[str]) -> int:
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
            git_patch_workspace(deadline),
            pytest_worker_runner(deadline),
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
