"""Scaffold the policy, inputs manifest, criteria settings and optional system plan of a first gated guarantee."""

import argparse
import sys
from pathlib import Path

from delivery_assurance.onboarding.scaffold.scaffold_service import ScaffoldRequest, scaffold
from delivery_assurance.platform.arguments import nonblank
from delivery_assurance.platform.documents import INCOMPLETE, GateError


def scaffold_cli_main(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(
        prog="delivery-assurance init",
        description=__doc__,
        allow_abbrev=False,
        epilog="Existing files are never overwritten. Exit 0 when every file was written.",
    )
    parser.add_argument("--root", type=Path, default=Path(), help="repository (default: .)")
    parser.add_argument(
        "--dir",
        type=Path,
        default=Path("assurance"),
        help="directory for the files, relative to --root (default: assurance)",
    )
    parser.add_argument(
        "--decision", type=nonblank, default="merge", help="policy decision (default: merge)"
    )
    parser.add_argument("--system", help="also write plan.json declaring this system")
    parser.add_argument(
        "--paths",
        nargs="+",
        metavar="PREFIX",
        help="with --system: repository path prefixes the system owns",
    )
    args = parser.parse_args(argv)
    if (args.system is None) != (args.paths is None):
        parser.error("--system and --paths must be given together")
    request = ScaffoldRequest(
        args.root, args.dir, args.decision, args.system, tuple(args.paths or ())
    )
    try:
        result = scaffold(request)
    except (GateError, OSError) as error:
        print(f"delivery-assurance init: {error}", file=sys.stderr)
        return INCOMPLETE
    for path in result.created:
        print(f"created {path}")
    print("\nNext steps:")
    for line in result.next_steps:
        print(f"  {line}")
    return 0
