"""Produce candidate-bound evidence from any test command, for stacks without pytest.

One run directory holds one evaluation's record, the command's streamed log and, when a JUnit
testcase decides the outcome, a copy of the report. The layout, record size limit and
candidate binding follow the pytest producer's conventions.
"""

import json
import os
import tempfile
from dataclasses import dataclass
from pathlib import Path
from typing import Protocol

from delivery_assurance.evidence.command_run.command_run_domain import (
    FAILURE,
    PASSED,
    command_verdict,
)
from delivery_assurance.evidence.test_run.test_run_service import (
    MAX_RECORD_BYTES,
    candidate_artifact,
)
from delivery_assurance.platform.digests import file_digest
from delivery_assurance.platform.documents import STABLE_ID, GateError, matches, publish_text
from delivery_assurance.platform.process import (
    UNLIMITED,
    Deadline,
    ProcessRequest,
    ProcessResult,
    ProcessStatus,
)

COMMAND_EVIDENCE_DIR = "DELIVERY_ASSURANCE_COMMAND_EVIDENCE_DIR"
ARTIFACT_VARIABLE = "DELIVERY_ASSURANCE_TEST_ARTIFACT"
LOG_NAME = "command.log"
JUNIT_NAME = "junit.xml"
_COPY_CHUNK_BYTES = 64 * 1024


@dataclass(frozen=True)
class CommandRun:
    evaluation: str
    command: tuple[str, ...]
    artifact: Path
    candidate: str
    environment: str
    output: Path
    timeout_seconds: int
    cwd: Path
    junit: Path | None = None
    testcase: str | None = None
    provenance: Path | None = None


class CommandLauncher(Protocol):
    def __call__(self, request: ProcessRequest) -> ProcessResult:
        """Run the command to completion and report how it ended."""
        ...


def command_launcher(deadline: Deadline = UNLIMITED) -> CommandLauncher:
    """Return the launcher that runs the command under the command-wide deadline."""
    from delivery_assurance.evidence.command_run.gateways.command_process import (  # noqa: PLC0415
        CommandProcess,
    )

    return CommandProcess(deadline)


def observe_testcase(report: Path, testcase: str) -> str:
    """Return the named testcase's outcome in ``report``; raise ``GateError`` if unreadable."""
    from delivery_assurance.evidence.command_run.gateways.junit_testcase import (  # noqa: PLC0415
        read_testcase,
    )

    return read_testcase(report, testcase)


def _validate(run: CommandRun) -> None:
    if not matches(STABLE_ID, run.evaluation):
        raise GateError(f"invalid evaluation ID {run.evaluation!r}")
    if not run.command or not run.command[0]:
        raise GateError("give the command to run after --")
    if (run.junit is None) != (run.testcase is None):
        raise GateError("--junit and --testcase must be given together")


def _copy_report(source: Path, target: Path) -> None:
    """Copy the JUnit report in fixed-size chunks so the record binds the bytes it read."""
    with source.open("rb") as reader, target.open("wb") as writer:
        while chunk := reader.read(_COPY_CHUNK_BYTES):
            writer.write(chunk)


def _observe_junit(run: CommandRun, directory: Path, log: Path) -> dict[str, object]:
    testcase = str(run.testcase)
    report = directory / JUNIT_NAME
    if run.junit is None or not run.junit.is_file():
        return {"testcase": testcase, "outcome": "missing", "report_digest": None}
    try:
        _copy_report(run.junit, report)
        outcome = observe_testcase(report, testcase)
    except (GateError, OSError) as error:
        with log.open("a", encoding="utf-8") as stream:
            stream.write(f"\nJUnit report unreadable: {error}\n")
        report.unlink(missing_ok=True)
        return {"testcase": testcase, "outcome": "unreadable", "report_digest": None}
    return {"testcase": testcase, "outcome": outcome, "report_digest": file_digest(report)}


def produce_command_evidence(run: CommandRun, launch: CommandLauncher) -> Path:
    """Run the command once and publish its record; return the fresh run directory."""
    _validate(run)
    artifact = candidate_artifact(run.artifact, run.candidate, run.provenance)
    run.output.mkdir(parents=True, exist_ok=True)
    directory = Path(tempfile.mkdtemp(prefix="command-", dir=run.output))
    log = directory / LOG_NAME
    environment = {**os.environ, ARTIFACT_VARIABLE: str(run.artifact)}
    result = launch(ProcessRequest(run.command, run.cwd, log, run.timeout_seconds, environment))
    is_completed = result.status is ProcessStatus.EXITED
    if not is_completed:
        with log.open("a", encoding="utf-8") as stream:
            stream.write(f"\ncommand incomplete: {result.describe('command')}\n")
    if file_digest(run.artifact) != artifact:
        raise GateError("release artifact changed during verification")
    junit = _observe_junit(run, directory, log) if run.testcase is not None else None
    outcome, detail = command_verdict(
        is_completed=is_completed,
        exit_code=result.exit_code,
        testcase_outcome=None if junit is None else str(junit["outcome"]),
    )
    record = {
        "id": run.evaluation,
        "candidate": run.candidate,
        "environment": run.environment,
        "outcome": outcome,
        "detail": detail,
        "artifact": artifact,
        "command": list(run.command),
        "status": result.status.value,
        "exit_code": result.exit_code if is_completed else None,
        "log_digest": file_digest(log),
        "junit": junit,
    }
    text = json.dumps(record, indent=2)
    if len(text.encode()) > MAX_RECORD_BYTES:
        raise GateError(f"command evidence record exceeds {MAX_RECORD_BYTES} bytes")
    publish_text(directory / f"{run.evaluation}.json", text)
    return directory


def verify_junit(directory: Path, junit: object) -> str | None:
    """Return the recorded testcase outcome after checking a verified one against the report.

    Only ``passed`` and ``failure`` can decide an outcome, so only they need the report copy;
    every other recorded testcase outcome is incomplete whatever the report says.
    """
    if junit is None:
        return None
    if not isinstance(junit, dict) or not isinstance(junit.get("testcase"), str):
        raise GateError("command evidence has an invalid JUnit observation")
    outcome = junit.get("outcome")
    if outcome not in (PASSED, FAILURE):
        return str(outcome)
    report = directory / JUNIT_NAME
    if junit.get("report_digest") != file_digest(report):
        raise GateError("JUnit report digest does not match the command evidence")
    if observe_testcase(report, junit["testcase"]) != outcome:
        raise GateError("JUnit testcase outcome disagrees with the command evidence")
    return str(outcome)
