"""Repeated runs pass or fail only when they agree; a flaky test is incomplete (dat-prd.7)."""

import unittest

from delivery_assurance.evidence.test_run.test_run_domain import (
    RunOutcome,
    combine_runs,
    run_directory_name,
)

PASS, FAIL = RunOutcome("pass"), RunOutcome("fail")


class CombineRunsTests(unittest.TestCase):
    def test_no_runs_is_incomplete(self):
        self.assertEqual(combine_runs([]).outcome, "incomplete")

    def test_one_run_keeps_its_own_outcome(self):
        for single in (PASS, FAIL, RunOutcome("skipped", "why"), RunOutcome("incomplete", "x")):
            with self.subTest(single=single):
                self.assertEqual(combine_runs([single]), single)

    def test_agreeing_runs_pass_or_fail(self):
        self.assertEqual(combine_runs([PASS] * 20), PASS)
        self.assertEqual(combine_runs([FAIL, FAIL]), FAIL)

    def test_mixed_pass_and_fail_is_flaky(self):
        combined = combine_runs([PASS, FAIL, PASS])
        self.assertEqual(combined, RunOutcome("incomplete", "flaky: 2 of 3 runs passed"))
        self.assertEqual(combine_runs([FAIL, PASS]).detail, "flaky: 1 of 2 runs passed")

    def test_skipped_or_incomplete_run_blocks_agreement(self):
        combined = combine_runs([PASS, RunOutcome("incomplete", "timeout"), PASS])
        self.assertEqual(combined.outcome, "incomplete")
        self.assertEqual(combined.detail, "flaky: 2 of 3 runs passed (run 2 incomplete: timeout)")
        combined = combine_runs([FAIL, RunOutcome("skipped")])
        self.assertEqual(combined.detail, "flaky: 0 of 2 runs passed (run 2 skipped)")
        skipped = RunOutcome("skipped", "unavailable")
        self.assertEqual(combine_runs([skipped, skipped]).outcome, "incomplete")

    def test_run_directories(self):
        self.assertEqual(run_directory_name(1, 1), ".")
        self.assertEqual(run_directory_name(1, 2), "run-1")
        self.assertEqual(run_directory_name(20, 20), "run-20")


if __name__ == "__main__":
    unittest.main()
