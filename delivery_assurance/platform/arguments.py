"""Shared command-line argument types and gate diagnostics."""

import argparse
import json
import shutil
import sys
from collections.abc import Sequence
from pathlib import Path
from typing import Never, Protocol

from delivery_assurance.platform.documents import (
    CONTRADICTION,
    FINGERPRINT,
    INCOMPLETE,
    GateError,
    matches,
)


class DiagnosticLine(Protocol):
    """What a command reports for one failed evaluation, or for ``@gate``."""

    @property
    def ident(self) -> str: ...
    @property
    def status(self) -> int: ...
    @property
    def message(self) -> str: ...
    @property
    def log(self) -> Path | None: ...
    @property
    def evidence(self) -> str | None: ...


MAX_TIMEOUT_SECONDS = 86400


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


def report_all(diagnostics: Sequence[DiagnosticLine]) -> None:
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
