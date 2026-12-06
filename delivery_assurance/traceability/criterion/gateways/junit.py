"""Read JUnit XML test reports into outcomes keyed by the criteria scan's test identifiers."""

# Expat refuses entity expansion attacks and external entities by default; size is capped.
import xml.etree.ElementTree as ET
from collections.abc import Iterable
from pathlib import Path, PurePosixPath

from delivery_assurance.traceability.criterion.criterion_service import (
    ConfigurationError,
    TestOutcome,
)

REPORT_LIMIT_BYTES = 64 * 1024 * 1024
_PRECEDENCE = {TestOutcome.FAILED: 3, TestOutcome.PASSED: 2, TestOutcome.SKIPPED: 1}


def _outcome(case: ET.Element) -> TestOutcome:
    tags = {child.tag for child in case}
    if tags & {"failure", "error"}:
        return TestOutcome.FAILED
    if "skipped" in tags:
        return TestOutcome.SKIPPED
    return TestOutcome.PASSED


def _python_node(classname: str, name: str, test_files: set[str]) -> str | None:
    """Map pytest's dotted ``classname`` to ``path.py::Class::name`` using known test files."""
    parts = classname.split(".")
    for split in range(len(parts), 0, -1):
        path = "/".join(parts[:split]) + ".py"
        if path in test_files:
            return "::".join([path, *parts[split:], name])
    return None


def _node(case: ET.Element, test_files: set[str]) -> str | None:
    name = case.get("name", "").partition("[")[0].strip()
    if not name:
        return None
    node = _python_node(case.get("classname", ""), name, test_files)
    file = case.get("file")
    if node is None and file:
        node = f"{PurePosixPath(file).as_posix().removeprefix('./')}::{name}"
    return node


def read_junit(paths: Iterable[Path], test_files: set[str]) -> dict[str, TestOutcome]:
    """Return the combined outcome per test node across every report and parameter case.

    A failure anywhere wins, then a pass, then a skip. Cases that cannot be mapped to a
    test file are ignored; JavaScript and other non-Python reports need a ``file`` attribute.
    """
    outcomes: dict[str, TestOutcome] = {}
    for path in paths:
        try:
            if path.stat().st_size > REPORT_LIMIT_BYTES:
                raise ConfigurationError(f"{path} exceeds {REPORT_LIMIT_BYTES} bytes")
            cases = [
                element
                for _, element in ET.iterparse(path)  # noqa: S314 — see the import note.
                if element.tag == "testcase"
            ]
        except (OSError, ET.ParseError) as error:
            raise ConfigurationError(f"cannot read test results {path}: {error}") from error
        for case in cases:
            node = _node(case, test_files)
            if node is None:
                continue
            outcome = _outcome(case)
            previous = outcomes.get(node)
            if previous is None or _PRECEDENCE[outcome] > _PRECEDENCE[previous]:
                outcomes[node] = outcome
    return outcomes
