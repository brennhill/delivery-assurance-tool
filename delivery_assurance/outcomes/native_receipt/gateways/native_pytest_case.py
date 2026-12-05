"""Run one exact pytest case with the native observer plugin in an isolated checkout."""

import tempfile
from dataclasses import dataclass
from pathlib import Path

from delivery_assurance.platform.documents import GateError
from delivery_assurance.platform.process import ProcessRequest, ProcessStatus, run_process

OBSERVER_PLUGIN = "delivery_assurance.outcomes.native_receipt.gateways.native_pytest_observer"
"""The pytest plugin module the runner loads with ``-p``."""


@dataclass(frozen=True)
class NativeCaseOutput:
    returncode: int
    report: bytes
    log: bytes


def run_native_case(  # noqa: PLR0913 — one complete launch description.
    python: str,
    root: Path,
    selector: str,
    timeout_seconds: int,
    *,
    max_report_bytes: int,
    max_log_bytes: int,
) -> NativeCaseOutput:
    """Run ``python -m pytest -p <observer> ... <selector>`` in ``root``; stop it on timeout."""
    with tempfile.TemporaryDirectory(prefix="native-outcome-") as directory:
        report = Path(directory) / "report.json"
        log = Path(directory) / "native.log"
        command = (
            python,
            "-m",
            "pytest",
            "-p",
            OBSERVER_PLUGIN,
            "--outcome-native-report",
            str(report),
            "-q",
            selector,
        )
        outcome = run_process(ProcessRequest(command, root, log, timeout_seconds))
        if outcome.status is not ProcessStatus.EXITED or outcome.exit_code is None:
            raise GateError("native test execution incomplete")
        if not report.is_file() or report.stat().st_size > max_report_bytes:
            raise GateError("missing/oversized native report")
        if log.stat().st_size > max_log_bytes:
            raise GateError("oversized native log")
        return NativeCaseOutput(outcome.exit_code, report.read_bytes(), log.read_bytes())
