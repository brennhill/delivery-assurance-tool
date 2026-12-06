"""Criteria read real test outcomes: failing, skipped and unrun linked tests are findings."""

import json
import subprocess
import sys
import unittest

from delivery_assurance.traceability.criterion.criterion_service import TestOutcome
from delivery_assurance.traceability.criterion.gateways.junit import read_junit
from tests.traceability.criterion.test_criteria import CriteriaCase

CLASS_TEST = """import pytest


class TestDelivery:
    @pytest.mark.criterion("notifications.SC1")
    @pytest.mark.parametrize("n", [1, 2])
    def test_delivers(self, n):
        assert n
"""


def junit(*cases):
    body = "".join(cases)
    return f'<?xml version="1.0"?><testsuites><testsuite name="s">{body}</testsuite></testsuites>'


def case(classname, name, child="", file=None):
    attribute = f' file="{file}"' if file else ""
    return f'<testcase classname="{classname}" name="{name}"{attribute}>{child}</testcase>'


class TestResultTests(CriteriaCase):
    def results(self, *cases):
        self.write("junit.xml", junit(*cases))
        return ("--test-results", "junit.xml")

    def test_passing_linked_test_is_clean(self):
        args = self.results(case("tests.test_notifications", "test_users_see_notifications"))
        code, _, err = self.run_tool(*args, lock=False)
        self.assertEqual(code, 0, err)

    def test_failing_linked_test_is_a_finding(self):
        args = self.results(
            case("tests.test_notifications", "test_users_see_notifications", "<failure/>")
        )
        self.assert_finding("linked-failing", "notifications.SC1", *args)

    def test_skipped_and_unrun_linked_tests_are_findings(self):
        args = self.results(
            case("tests.test_notifications", "test_users_see_notifications", "<skipped/>")
        )
        self.assert_finding("linked-skipped", "notifications.SC1", *args)
        args = self.results(case("tests.test_other", "test_unrelated"))
        self.assert_finding("linked-not-run", "notifications.SC1", *args)

    def test_class_parameters_combine_and_a_failure_wins(self):
        self.write("tests/test_notifications.py", CLASS_TEST)
        cls = "tests.test_notifications.TestDelivery"
        args = self.results(case(cls, "test_delivers[1]"), case(cls, "test_delivers[2]"))
        self.assertEqual(self.run_tool(*args, lock=False)[0], 0)
        args = self.results(
            case(cls, "test_delivers[1]"), case(cls, "test_delivers[2]", "<error/>")
        )
        self.assert_finding("linked-failing", "notifications.SC1", *args)

    def test_javascript_results_match_by_file_and_title_suffix(self):
        self.write("tests/test_notifications.py", "")
        self.write(
            "web/inbox.test.ts",
            '// criterion: notifications.SC1\nit("shows new notifications", () => {});\n',
        )
        args = self.results(
            case("Inbox", "Inbox shows new notifications", file="web/inbox.test.ts")
        )
        code, _, err = self.run_tool("--tests", "web/*.test.ts", *args, lock=False)
        self.assertEqual(code, 0, err)

    def test_json_reports_each_linked_outcome(self):
        args = self.results(
            case("tests.test_notifications", "test_users_see_notifications", "<skipped/>")
        )
        code, out, _ = self.run_tool("--json", *args, lock=False)
        self.assertEqual(code, 1)
        criterion = next(c for c in json.loads(out)["criteria"] if c["id"] == "notifications.SC1")
        self.assertEqual(
            criterion["test_outcomes"],
            {"tests/test_notifications.py::test_users_see_notifications": "skipped"},
        )

    def test_unreadable_results_are_a_configuration_error(self):
        self.write("junit.xml", "<testsuite><testcase")
        code, _, err = self.run_tool("--test-results", "junit.xml", lock=False)
        self.assertEqual(code, 2)
        self.assertIn("cannot read test results", err)

    def test_link_without_a_test_is_a_finding(self):
        self.write("tests/test_stray.py", "# Criterion: notifications.SC1\n")
        self.assert_finding("link-without-test", "notifications.SC1")

    def test_one_line_docstring_links(self):
        self.write(
            "tests/test_notifications.py",
            'def test_inbox():\n    """Criterion: notifications.SC1"""\n',
        )
        code, _, err = self.run_tool(lock=False)
        self.assertEqual(code, 0, err)


class RealPytestReportTests(CriteriaCase):
    def test_reads_a_report_written_by_pytest(self):
        self.write("tests/test_notifications.py", CLASS_TEST)
        report = self.root / "junit.xml"
        subprocess.run(
            [
                sys.executable,
                "-m",
                "pytest",
                "-q",
                "-p",
                "no:cacheprovider",
                f"--junitxml={report}",
            ],
            cwd=self.root,
            check=False,
            capture_output=True,
        )
        outcomes = read_junit([report], {"tests/test_notifications.py"})
        self.assertEqual(
            outcomes,
            {"tests/test_notifications.py::TestDelivery::test_delivers": TestOutcome.PASSED},
        )


if __name__ == "__main__":
    unittest.main()
