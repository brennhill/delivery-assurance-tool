"""Pending criteria and reviewed decisions expire instead of becoming permanent gaps."""

import json
import unittest

from tests.traceability.criterion.test_criteria import CriteriaCase

PENDING = "- **[notifications.SC2]** (pending: worker not built{suffix}) Notifications retry.\n"
DECIDED = (
    "- **[notifications.SC3]** (decision: Owner, 2026-01-01, https://example.invalid/1{suffix}) "
    "Old messages are archived.\n"
)


class ExpiryTests(CriteriaCase):
    def doc(self, pending_suffix="", decision_suffix=""):
        self.write(
            "docs/goals/notifications.md",
            "## Success criteria\n\n"
            "- **[notifications.SC1]** Users see new notifications.\n"
            + PENDING.format(suffix=pending_suffix)
            + DECIDED.format(suffix=decision_suffix),
        )

    def lock(self, today="2026-01-01"):
        code, _, err = self.run_tool("--write-lock", "--today", today)
        self.assertEqual(code, 0, err)
        return json.loads((self.root / "criteria.lock.json").read_text())

    def test_lock_records_first_pending_day_and_keeps_it(self):
        self.doc()
        self.assertEqual(self.lock()["pending_since"], {"notifications.SC2": "2026-01-01"})
        self.assertEqual(
            self.lock("2026-02-01")["pending_since"], {"notifications.SC2": "2026-01-01"}
        )

    def test_pending_expires_after_the_default_age(self):
        self.doc()
        self.lock()
        code, _, err = self.run_tool("--today", "2026-03-25")
        self.assertEqual(code, 0, err)
        self.assertIn("expiring notifications.SC2 expires 2026-04-01", err)
        self.assertEqual(self.run_tool("--today", "2026-04-01")[0], 0)
        code, _, err = self.run_tool("--today", "2026-04-02")
        self.assertEqual(code, 1)
        self.assertIn(": pending-expired: notifications.SC2: line 4: expired 2026-04-01", err)

    def test_configured_age_and_explicit_until(self):
        self.doc()
        self.lock()
        self.write("criteria.json", json.dumps({"pending_max_days": 10}))
        code, _, err = self.run_tool("--config", "criteria.json", "--today", "2026-01-12")
        self.assertIn("pending-expired", err)
        self.assertEqual(code, 1)
        self.doc(pending_suffix="; until: 2026-06-30")
        self.assertEqual(self.run_tool("--today", "2026-06-30")[0], 0)
        self.assertIn("pending-expired", self.run_tool("--today", "2026-07-01")[2])

    def test_unrecorded_pending_fails_closed_with_a_lock(self):
        self.doc()
        self.lock()
        self.write(
            "docs/goals/notifications.md",
            "## Success criteria\n\n"
            "- **[notifications.SC1]** (pending: rework) Users see new notifications.\n"
            + PENDING.format(suffix="")
            + DECIDED.format(suffix=""),
        )
        code, _, err = self.run_tool("--today", "2026-01-02")
        self.assertEqual(code, 1)
        self.assertIn(": pending-unrecorded: notifications.SC1:", err)
        self.assertEqual(self.run_tool("--no-lock", "--today", "2026-01-02")[0], 0)

    def test_decision_review_date(self):
        self.doc(decision_suffix="; review: 2026-05-01")
        self.lock("2026-04-15")
        self.assertEqual(self.run_tool("--today", "2026-05-01")[0], 0)
        code, _, err = self.run_tool("--today", "2026-05-02")
        self.assertEqual(code, 1)
        self.assertIn(": decision-review-due: notifications.SC3:", err)

    def test_invalid_expiry_dates_are_findings(self):
        self.doc(pending_suffix="; until: 2026-02-30", decision_suffix="; until: 2026-05-01")
        code, _, err = self.run_tool("--no-lock", "--today", "2026-01-01")
        self.assertEqual(code, 1)
        self.assertEqual(err.count(": expiry-invalid:"), 2, err)

    def test_invalid_settings_and_lock_dates(self):
        self.write("criteria.json", json.dumps({"pending_max_days": 0}))
        self.assertEqual(self.run_tool("--config", "criteria.json")[0], 2)
        self.write(
            "criteria.lock.json",
            json.dumps({"version": 1, "criteria": {}, "pending_since": {"x": "soon"}}),
        )
        code, _, err = self.run_tool()
        self.assertEqual(code, 2)
        self.assertIn("YYYY-MM-DD", err)


if __name__ == "__main__":
    unittest.main()
