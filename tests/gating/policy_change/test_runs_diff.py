"""Lowering an evaluation's required runs needs approval; raising them does not (dat-prd.7)."""

import unittest
from pathlib import Path

from delivery_assurance.gating.policy_change.policy_change_service import ChangeKind, diff_policies

A = "sha256:" + "a" * 64


def policy(runs=None):
    data: dict[str, object] = {"version": 1, "decisions": {"merge": {"E1": A, "E2": A}}}
    if runs is not None:
        data["runs"] = runs
    return data


class RunsDiffTests(unittest.TestCase):
    def changes(self, before, after):
        diff = diff_policies(before, after, Path())
        return {(item.kind, item.change) for item in diff.changes}, diff.unapproved

    def test_raising_or_adding_runs_is_strengthening(self):
        for before, after in (
            (policy(), policy({"E1": 3})),
            (policy({"E1": 2}), policy({"E1": 3})),
            (policy({"E1": 1}), policy({"E1": 2})),
        ):
            with self.subTest(before=before, after=after):
                changes, unapproved = self.changes(before, after)
                self.assertEqual(changes, {(ChangeKind.STRENGTHENING, "raise runs E1")})
                self.assertEqual(unapproved, [])

    def test_lowering_or_removing_runs_is_weakening(self):
        for before, after in (
            (policy({"E1": 3}), policy({"E1": 2})),
            (policy({"E1": 3}), policy({})),
            (policy({"E1": 3}), policy()),
            (policy({"E1": 2}), policy({"E1": 1})),
        ):
            with self.subTest(before=before, after=after):
                changes, unapproved = self.changes(before, after)
                self.assertEqual(changes, {(ChangeKind.WEAKENING, "lower runs E1")})
                self.assertEqual(unapproved, ["lower runs E1"])

    def test_equivalent_single_run_spellings_are_not_changes(self):
        for before, after in ((policy({"E1": 1}), policy()), (policy(), policy({}))):
            with self.subTest(before=before, after=after):
                self.assertEqual(self.changes(before, after), (set(), []))

    def test_unknown_shapes_are_weakening(self):
        changes, _ = self.changes(policy({"E1": 3}), policy({"E1": "9"}))
        self.assertEqual(changes, {(ChangeKind.WEAKENING, "change runs E1")})
        changes, _ = self.changes(policy({"E1": 3}), policy({"E1": True}))
        self.assertEqual(changes, {(ChangeKind.WEAKENING, "change runs E1")})
        changes, _ = self.changes(policy({"E1": 3}), policy([3]))
        self.assertEqual(changes, {(ChangeKind.WEAKENING, "change policy runs")})

    def test_an_approval_covers_exactly_the_lowered_evaluation(self):
        approval = {
            "change": "lower runs E1",
            "approver": "Owner",
            "date": "2026-12-05",
            "record": "https://example.invalid/r/1",
        }
        after = {**policy({"E1": 2, "E2": 2}), "approvals": [approval]}
        _, unapproved = self.changes(policy({"E1": 3, "E2": 3}), after)
        self.assertEqual(unapproved, ["lower runs E2"])

    def test_run_changes_do_not_touch_decisions(self):
        changes, _ = self.changes(policy({"E1": 2}), policy({"E1": 4, "E2": 2}))
        self.assertEqual(
            changes,
            {
                (ChangeKind.STRENGTHENING, "raise runs E1"),
                (ChangeKind.STRENGTHENING, "raise runs E2"),
            },
        )


if __name__ == "__main__":
    unittest.main()
