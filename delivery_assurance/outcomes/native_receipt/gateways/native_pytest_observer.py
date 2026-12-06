"""Thin native pytest reporting hook, loaded only by the protected runner recipe.

The runner loads it with ``-p delivery_assurance.outcomes.native_receipt.gateways.
native_pytest_observer``. It reports actual test lifecycle and assertion exceptions. It does not
issue trusted receipts or turn candidate-owned files into attestations.
"""

import json
from collections.abc import Generator
from pathlib import Path

import pytest


def pytest_addoption(parser: pytest.Parser) -> None:
    parser.addoption("--outcome-native-report", action="store", required=True)


class Observer:
    def __init__(self, path: str) -> None:
        self.path = Path(path)
        self.events: list[dict[str, object]] = []

    @pytest.hookimpl(wrapper=True)
    def pytest_runtest_makereport(
        self, item: pytest.Item, call: pytest.CallInfo[None]
    ) -> Generator[None, pytest.TestReport, pytest.TestReport]:
        del item
        report = yield
        self.events.append(
            {
                "selector": report.nodeid,
                "phase": report.when,
                "outcome": report.outcome,
                "assertion_failure": call.excinfo is not None
                and call.excinfo.errisinstance(AssertionError),
                "xfail": hasattr(report, "wasxfail"),
            }
        )
        return report

    def pytest_sessionfinish(self, session: pytest.Session, exitstatus: int) -> None:
        del session
        self.path.write_text(
            json.dumps({"version": 1, "events": self.events, "exit_code": int(exitstatus)}),
            encoding="utf-8",
        )


def pytest_configure(config: pytest.Config) -> None:
    config.pluginmanager.register(
        Observer(config.getoption("--outcome-native-report")), "outcome-native-observer"
    )
