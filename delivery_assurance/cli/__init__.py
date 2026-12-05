"""Command-line entry point: dispatch, shared argument types, and gate diagnostics."""

import argparse
import json
import shutil
import sys
from pathlib import Path
from typing import TYPE_CHECKING, Never

from delivery_assurance.core import CONTRADICTION, FINGERPRINT, INCOMPLETE, GateError, matches

if TYPE_CHECKING:
    from delivery_assurance.gate import Diagnostic

MAX_TIMEOUT_SECONDS = 86400
COMMANDS = ("systems", "criteria", "pytest-evidence", "fingerprints", "policy-diff")


def report(
    ident: str, status: int, message: str, log: Path | None = None, evidence: str | None = None
) -> None:
    kind = "contradiction" if status == CONTRADICTION else "incomplete"
    pointers = []
    if evidence is not None:
        pointers.append(f"evidence {json.dumps(evidence)}")
    if log is not None:
        pointers.append(f"log {json.dumps(str(log))}")
    suffix = f" ({', '.join(pointers)})" if pointers else ""
    message = message.replace("\r", r"\r").replace("\n", r"\n")
    print(f"{ident} {kind} - {message}{suffix}", file=sys.stderr)


def report_all(diagnostics: "list[Diagnostic]") -> None:
    for item in diagnostics:
        report(item.ident, item.status, item.message, item.log, item.evidence)


class GateParser(argparse.ArgumentParser):
    """Report argument errors as incomplete gate decisions."""

    def error(self, message: str) -> Never:
        report("@gate", INCOMPLETE, message)
        raise SystemExit(INCOMPLETE)


def positive_int(value: str) -> int:
    number = int(value)
    if not 1 <= number <= MAX_TIMEOUT_SECONDS:
        raise argparse.ArgumentTypeError("expected seconds from 1 through 86400")
    return number


def nonblank(value: str) -> str:
    if not value.strip():
        raise argparse.ArgumentTypeError("expected a nonblank value")
    return value


def sha256_digest(value: str) -> str:
    if not matches(FINGERPRINT, value):
        raise argparse.ArgumentTypeError("expected a SHA-256 digest")
    return value


def add_limits(parser: argparse.ArgumentParser, subject: str) -> None:
    parser.add_argument(
        "--timeout",
        default=300,
        type=positive_int,
        help=f"seconds per {subject} (default: 300)",
    )
    parser.add_argument(
        "--deadline",
        type=positive_int,
        help="seconds for the whole command across every subprocess (default: no limit)",
    )


def resolve_executable(name: str) -> str:
    executable = shutil.which(name)
    if executable is None:
        raise GateError(f"could not find executable {name!r}")
    return str(Path(executable).absolute())


def main(argv: list[str] | None = None) -> int:
    argv = sys.argv[1:] if argv is None else argv
    command = argv[0] if argv and argv[0] in COMMANDS else None
    if command is None and argv and not argv[0].startswith("-"):
        print(
            f"delivery-assurance: unknown command {argv[0]!r}; "
            f"use one of {', '.join(COMMANDS)} or gate options (see --help)",
            file=sys.stderr,
        )
        return INCOMPLETE
    if command == "systems":
        from delivery_assurance.cli.systems import main as command_main  # noqa: PLC0415
    elif command == "criteria":
        from delivery_assurance.cli.criteria import main as command_main  # noqa: PLC0415
    elif command == "pytest-evidence":
        from delivery_assurance.cli.pytest_evidence import main as command_main  # noqa: PLC0415
    elif command == "fingerprints":
        from delivery_assurance.cli.fingerprints import main as command_main  # noqa: PLC0415
    elif command == "policy-diff":
        from delivery_assurance.cli.policy_diff import main as command_main  # noqa: PLC0415
    else:
        from delivery_assurance.cli.gate import main as command_main  # noqa: PLC0415

        return command_main(argv)
    return command_main(argv[1:])
