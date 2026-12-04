"""Thin native pytest reporting hook, loaded only by the protected runner recipe.

This module reports actual test lifecycle and assertion exceptions. It does not
issue trusted receipts or turn candidate-owned files into attestations.
"""
import json
from pathlib import Path

import pytest


def pytest_addoption(parser):
    parser.addoption('--outcome-native-report', action='store', required=True)


class Observer:
    def __init__(self, path):
        self.path = Path(path)
        self.events = []

    @pytest.hookimpl(wrapper=True)
    def pytest_runtest_makereport(self, item, call):
        report = yield
        self.events.append({'selector': report.nodeid, 'phase': report.when, 'outcome': report.outcome,
                            'assertion_failure': call.excinfo is not None and call.excinfo.errisinstance(AssertionError),
                            'xfail': hasattr(report, 'wasxfail')})
        return report

    def pytest_sessionfinish(self, session, exitstatus):
        self.path.write_text(json.dumps({'version': 1, 'events': self.events, 'exit_code': int(exitstatus)}), encoding='utf-8')


def pytest_configure(config):
    config.pluginmanager.register(Observer(config.getoption('--outcome-native-report')), 'outcome-native-observer')
