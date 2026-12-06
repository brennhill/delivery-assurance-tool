"""Exact native pytest-case results: run inputs, the observer report and its outcome."""

from dataclasses import dataclass
from datetime import datetime

from delivery_assurance.outcomes.outcome_declaration.outcome_declaration_domain import (
    mapping,
    require,
    versioned,
)
from delivery_assurance.platform.documents import GateError, parse_json

ADAPTER = "native-test-v1"
CAPABILITY = "native-test-result-v1"
MAX_NATIVE_REPORT_BYTES = 1_000_000
MAX_NATIVE_LOG_BYTES = 8_000_000
NATIVE_PHASES = ("setup", "call", "teardown")
NATIVE_FAILURE_EXIT_CODE = 1


@dataclass(frozen=True)
class ExecutionInputs:
    """Actual immutable inputs independently resolved by the protected launcher."""

    candidate: str
    environment: str
    adapter_digest: str
    input_digest: str
    candidate_components: dict[str, str]


@dataclass(frozen=True)
class NativeRun:
    inputs: ExecutionInputs
    started_at: datetime
    finished_at: datetime
    returncode: int
    report: bytes
    log: bytes


def _check_events(events: object, selector: str) -> dict[str, object]:
    """Require exactly the setup, call and teardown of ``selector``; return the call event."""
    if not isinstance(events, list) or len(events) != len(NATIVE_PHASES):
        raise GateError("missing or non-exact native case")
    for row, phase in zip(events, NATIVE_PHASES, strict=True):
        mapping(row, ("selector", "phase", "outcome", "assertion_failure", "xfail"))
        require(
            row["selector"] == selector and row["phase"] == phase and row["xfail"] is False,
            "native case identity or status mismatch",
        )
        require(type(row["assertion_failure"]) is bool, "invalid native assertion status")
        if phase != "call":
            require(
                row["outcome"] == "passed" and not row["assertion_failure"],
                "native setup/teardown incomplete",
            )
    call: dict[str, object] = events[1]
    return call


def exact_outcome(report: bytes, selector: str, returncode: int) -> str:
    """Return ``pass`` or ``fail`` only for a completed assertion of exactly ``selector``."""
    try:
        raw = versioned(parse_json(report.decode("utf-8")), ("events", "exit_code"))
    except (UnicodeError, ValueError, RecursionError) as error:
        raise GateError("invalid native test report") from error
    require(
        type(raw["exit_code"]) is int and raw["exit_code"] == returncode, "native status mismatch"
    )
    call = _check_events(raw["events"], selector)
    if returncode == 0 and call["outcome"] == "passed" and call["assertion_failure"] is False:
        return "pass"
    if (
        returncode == NATIVE_FAILURE_EXIT_CODE
        and call["outcome"] == "failed"
        and call["assertion_failure"] is True
    ):
        return "fail"
    raise GateError("native assertion did not complete")
