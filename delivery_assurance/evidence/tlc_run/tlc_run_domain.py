"""Decide a bounded TLA+ evaluation's outcome from the pinned TLC release's exit status."""

from dataclasses import dataclass
from pathlib import Path

from delivery_assurance.platform.documents import CONTRADICTION, INCOMPLETE

TLC_SHA256 = "05d7411488abe0abaa2a9f6c8cbb2a1cfa5003e25775b3b8e4c80999bb32f63e"
"""SHA-256 of the TLC 1.8.0 release JAR; any other JAR is never executed."""
TLC_VIOLATIONS = frozenset({11, 12, 13, 14})
"""TLC 1.8.0 exit statuses for a deadlock, safety, liveness and assertion violation."""


@dataclass(frozen=True)
class TlcRun:
    """One trusted evaluation: the model, its configuration, the checker and its limits."""

    model: Path
    config: Path
    jar: Path
    log_dir: Path
    java: str
    timeout: int


def tlc_verdict(exit_code: int | None) -> tuple[int, str]:
    """Return the gate status and detail: a timeout or any unknown exit is incomplete."""
    if exit_code == 0:
        return 0, "TLC completed (exit 0)"
    if exit_code in TLC_VIOLATIONS:
        return CONTRADICTION, f"TLC found a violation (exit {exit_code})"
    if exit_code is None:
        return INCOMPLETE, "TLC timed out"
    return INCOMPLETE, f"TLC failed (exit {exit_code})"
