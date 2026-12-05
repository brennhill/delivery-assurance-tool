"""Run one pytest node and record its actual setup, call, and teardown outcomes."""

import hashlib
import json
import sys
import sysconfig
from importlib.metadata import distributions
from pathlib import Path
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    import pytest


def toolchain_digest() -> str:
    """Hash installed distribution contents and the worker itself."""
    digest = hashlib.sha256()
    worker = Path(__file__).resolve()
    entries = {}
    for distribution in distributions(
        path=sorted({sysconfig.get_path("purelib"), sysconfig.get_path("platlib")})
    ):
        name = distribution.metadata["Name"]
        for file in distribution.files or ():
            if file.suffix == ".pyc" or ".." in file.parts or file.name == "RECORD":
                continue
            path = Path(str(distribution.locate_file(file)))
            if path.is_file():
                entries[f"{name}/{file}"] = path
    entries["delivery-assurance/worker"] = worker
    for name, path in sorted(entries.items()):
        with path.open("rb") as stream:
            value = hashlib.file_digest(stream, "sha256").hexdigest()
        digest.update(json.dumps([name, value]).encode("utf-8"))
    return "sha256:" + digest.hexdigest()


class TestObservation:
    def __init__(self, node: str) -> None:
        self.node = node
        self.phases: dict[str, list[str]] = {}
        self.assertion_failure = False
        self.deselected = False

    def pytest_runtest_makereport(self, item: "pytest.Item", call: "pytest.CallInfo[None]") -> None:
        if item.nodeid == self.node and call.when == "call" and call.excinfo is not None:
            self.assertion_failure = call.excinfo.errisinstance(AssertionError)

    def pytest_runtest_logreport(self, report: "pytest.TestReport") -> None:
        if report.nodeid == self.node:
            outcome = "skipped" if getattr(report, "wasxfail", None) is not None else report.outcome
            self.phases.setdefault(report.when, []).append(outcome)

    def pytest_deselected(self, items: list["pytest.Item"]) -> None:
        self.deselected = any(item.nodeid == self.node for item in items)

    def evaluate(self, status: int) -> tuple[str, str | None]:
        if ["skipped"] in self.phases.values():
            return "skipped", "pytest skipped the selected test"
        if self.phases.get("setup") == ["passed"] and self.phases.get("teardown") == ["passed"]:
            if status == 0 and self.phases.get("call") == ["passed"]:
                return "pass", None
            if status == 1 and self.phases.get("call") == ["failed"] and self.assertion_failure:
                return "fail", None
        if self.deselected:
            return "incomplete", "pytest deselected the required test"
        return "incomplete", f"pytest did not complete the required test (exit {status})"


def main(args: list[str]) -> int:
    if args == ["--fingerprint"]:
        print(toolchain_digest())  # noqa: T201
        return 0
    report, node, config, version, approved_toolchain = args
    if toolchain_digest() != approved_toolchain:
        print("pytest toolchain differs from the approved digest", file=sys.stderr)  # noqa: T201
        return 2
    import pytest  # noqa: PLC0415 — pytest is needed only in the verification environment.

    if pytest.__version__ != version:
        return 2
    observer = TestObservation(node)
    status = pytest.main(["-c", config, "--rootdir", str(Path.cwd()), node], plugins=[observer])
    if toolchain_digest() != approved_toolchain:
        print("pytest toolchain changed during verification", file=sys.stderr)  # noqa: T201
        return 2
    outcome, detail = observer.evaluate(status)
    Path(report).write_text(
        json.dumps({"test": node, "outcome": outcome, "detail": detail}), encoding="utf-8"
    )
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
