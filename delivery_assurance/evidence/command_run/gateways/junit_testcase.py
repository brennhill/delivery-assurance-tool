"""Read one named testcase's outcome from a JUnit XML report."""

# Expat refuses entity expansion attacks and external entities by default; size is capped.
import xml.etree.ElementTree as ET
from pathlib import Path

from delivery_assurance.evidence.command_run.command_run_domain import FAILURE, PASSED
from delivery_assurance.platform.documents import GateError

JUNIT_LIMIT_BYTES = 16 * 1024 * 1024


def _outcome(case: ET.Element) -> str:
    tags = {child.tag for child in case}
    if "error" in tags:
        return "error"
    if FAILURE in tags:
        return FAILURE
    if "skipped" in tags:
        return "skipped"
    return PASSED


def read_testcase(report: Path, name: str) -> str:
    """Return the outcome of the one testcase named ``name``, or ``missing`` when none is.

    A testcase matches by its ``name`` attribute or by ``classname.name``. Two matches are
    ambiguous and, like an oversized or malformed report, raise ``GateError``.
    """
    try:
        if report.stat().st_size > JUNIT_LIMIT_BYTES:
            raise GateError(f"JUnit report {report} exceeds {JUNIT_LIMIT_BYTES} bytes")
        outcomes = []
        for _, element in ET.iterparse(report):  # noqa: S314 — see the import note.
            if element.tag != "testcase":
                continue
            full = f"{element.get('classname', '')}.{element.get('name', '')}"
            if name in (element.get("name"), full):
                outcomes.append(_outcome(element))
            element.clear()
    except (OSError, ET.ParseError) as error:
        raise GateError(f"cannot read JUnit report {report}: {error}") from error
    if len(outcomes) > 1:
        raise GateError(f"JUnit report {report} names {len(outcomes)} testcases {name!r}")
    return outcomes[0] if outcomes else "missing"
