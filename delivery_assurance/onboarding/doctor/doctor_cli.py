"""Diagnose a setup before the first gate run: TruDAG, its validator plugin, the workspace, policy and environment."""

import argparse
import os
import sys
from pathlib import Path

from delivery_assurance.onboarding.doctor.doctor_service import (
    DoctorRequest,
    diagnose,
    trudag_probe,
    workspace_repository,
)
from delivery_assurance.platform.arguments import nonblank, sha256_digest
from delivery_assurance.platform.documents import INCOMPLETE


def doctor_cli_main(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(
        prog="delivery-assurance doctor",
        description=__doc__,
        allow_abbrev=False,
        epilog="Prints one line per check to stderr and changes nothing. "
        "Exit 0 when every check is ok, 2 when any check finds a problem.",
    )
    parser.add_argument("--workspace", type=Path, required=True, help="TSF workspace to check")
    parser.add_argument("--policy", type=Path, required=True, help="policy JSON to check")
    parser.add_argument("--decision", type=nonblank, required=True, help="policy decision")
    parser.add_argument(
        "--trudag", default="trudag", help="trusted trudag executable (default: trudag on PATH)"
    )
    parser.add_argument(
        "--inputs", type=Path, help="inputs manifest; check that fingerprints are current"
    )
    parser.add_argument("--runner", type=Path, help="runner specification; check that it loads")
    parser.add_argument(
        "--runner-digest", type=sha256_digest, help="with --runner: the digest it must have"
    )
    args = parser.parse_args(argv)
    if args.runner_digest is not None and args.runner is None:
        parser.error("--runner-digest requires --runner")
    request = DoctorRequest(
        workspace=args.workspace,
        policy=args.policy,
        decision=args.decision,
        trudag=args.trudag,
        inputs=args.inputs,
        runner=args.runner,
        runner_digest=args.runner_digest,
        environment=dict(os.environ),
    )
    results = diagnose(request, trudag_probe(), workspace_repository())
    for result in results:
        if result.fix is None:
            line = f"ok {result.check} - {result.detail}"
        else:
            line = f"problem {result.check} - {result.detail}. Fix: {result.fix}"
        print(line.replace("\r", r"\r").replace("\n", r"\n"), file=sys.stderr)
    return 0 if all(result.is_ok for result in results) else INCOMPLETE
