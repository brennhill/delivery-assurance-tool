"""Check or refresh policy fingerprints derived from each evaluation's declared inputs."""

import argparse
import json
import sys
from pathlib import Path

from delivery_assurance.evidence.fingerprint.fingerprint_service import (
    check_fingerprints,
    load_inputs,
)
from delivery_assurance.platform.documents import GateError, publish_text


def fingerprint_cli_main(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(
        prog="delivery-assurance fingerprints", description=__doc__, allow_abbrev=False
    )
    parser.add_argument("--policy", type=Path, required=True, help="version 1 or 2 policy JSON")
    parser.add_argument("--inputs", type=Path, required=True, help="inputs manifest JSON")
    parser.add_argument(
        "--write", action="store_true", help="replace stale fingerprints in the policy"
    )
    args = parser.parse_args(argv)
    try:
        report = check_fingerprints(args.policy, load_inputs(args.inputs))
        if args.write and report.stale:
            publish_text(args.policy, report.refreshed_policy)
    except (GateError, OSError) as error:
        print(f"delivery-assurance fingerprints: {error}", file=sys.stderr)
        return 2
    for entry in report.stale:
        action = "refreshed" if args.write else "stale"
        print(
            f"{entry.decision}/{entry.evaluation} {action} - {entry.field} "
            f"{json.dumps(entry.recorded)} != derived {entry.derived}",
            file=sys.stderr,
        )
    for ident in report.undeclared:
        print(
            f"{ident} note - no declared inputs; its fingerprint is maintained by hand",
            file=sys.stderr,
        )
    for ident in report.generated:
        print(
            f"{ident} note - generated from a criterion; refresh it with "
            "'criteria --emit-tsf DIR --policy POLICY'",
            file=sys.stderr,
        )
    for ident in report.unused:
        print(f"{ident} unused - declared inputs but no decision requires it", file=sys.stderr)
    return 1 if (report.stale and not args.write) or report.unused else 0
