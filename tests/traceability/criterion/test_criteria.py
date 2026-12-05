"""Plant requirement documents and tests, and check every criteria rule and the TSF emission."""

import contextlib
import io
import json
import tempfile
import time
import unittest
from pathlib import Path

from delivery_assurance.traceability.criterion.criterion_cli import criterion_cli_main as main
from delivery_assurance.traceability.criterion.criterion_service import Config, check_result, scan

DOC = """# Notifications

## Goal

- **[notifications.SC9]** Outside the section, never a criterion.

## Success criteria

- **[notifications.SC1]** Users see new notifications.
  Continued on the next line.
  - A nested note is not a criterion.
- **[notifications.SC2]** (pending: delivery worker not built) Notifications retry.

## Guardrails

- Not a criterion either.
"""

PY_TEST = """import pytest


@pytest.mark.criterion("notifications.SC1")
def test_users_see_notifications():
    pass
"""


class CriteriaCase(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.write("docs/goals/notifications.md", DOC)
        self.write("docs/goals/README.md", "## Success criteria\n\n- no id here\n")
        self.write("tests/test_notifications.py", PY_TEST)

    def write(self, relative, text):
        path = self.root / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)

    def run_tool(self, *args, lock=True):
        out, err = io.StringIO(), io.StringIO()
        extra = [] if lock else ["--no-lock"]
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = main(["--root", str(self.root), *extra, *args])
        return code, out.getvalue(), err.getvalue()

    def assert_finding(self, code_name, ident, *args, lock=False):
        code, _, err = self.run_tool(*args, lock=lock)
        self.assertEqual(code, 1, err)
        self.assertIn(f": {code_name}: {ident}:", err)


class CriteriaTests(CriteriaCase):
    def test_clean_tree_passes_and_reports_pending(self):
        code, out, err = self.run_tool(lock=False)
        self.assertEqual((code, out), (0, ""), err)
        self.assertIn("pending notifications.SC2: delivery worker not built", err)

    def test_unlinked_criterion_fails(self):
        self.write("tests/test_notifications.py", "def test_nothing():\n    pass\n")
        self.assert_finding("unlinked", "notifications.SC1")

    def test_pending_needs_reason(self):
        self.write(
            "docs/goals/notifications.md",
            DOC.replace("(pending: delivery worker not built)", "(pending)"),
        )
        self.assert_finding("pending-without-reason", "notifications.SC2")

    def test_unknown_id_in_test_fails(self):
        self.write(
            "tests/test_other.py",
            '@pytest.mark.criterion("notifications.SC7")\ndef test_x():\n    pass\n',
        )
        self.assert_finding("unknown-id", "notifications.SC7")

    def test_duplicate_id_fails_within_and_across_docs(self):
        self.write("docs/goals/notifications.md", DOC + "\n## Success criteria\n")
        doubled = DOC.replace("**[notifications.SC2]**", "**[notifications.SC1]**")
        self.write("docs/goals/notifications.md", doubled)
        self.assert_finding("duplicate-id", "notifications.SC1")

    def test_missing_id_and_wrong_prefix_fail(self):
        self.write(
            "docs/goals/schema.md",
            "## Success criteria\n\n- Plain item.\n- **[other.SC1]** Wrong.\n",
        )
        self.write("tests/test_schema.py", "# Criterion: other.SC1\n")
        code, _, err = self.run_tool(lock=False)
        self.assertEqual(code, 1)
        self.assertIn("docs/goals/schema.md: missing-id: -:", err)
        self.assertIn("docs/goals/schema.md: wrong-prefix: other.SC1:", err)

    def test_docstring_tag_and_several_ids_link(self):
        self.write(
            "tests/test_notifications.py",
            'def test_x():\n    """Proves it.\n\n    Criterion: notifications.SC1, notifications.SC2\n    """\n',
        )
        code, out, err = self.run_tool("--json", lock=False)
        self.assertEqual(code, 0, err)
        tests = {c["id"]: c["tests"] for c in json.loads(out)["criteria"]}
        self.assertEqual(tests["notifications.SC1"], ["tests/test_notifications.py::test_x"])
        self.assertEqual(tests["notifications.SC2"], ["tests/test_notifications.py::test_x"])

    def test_typescript_comment_links(self):
        self.write("tests/test_notifications.py", "")
        self.write(
            "web/src/inbox.test.ts",
            "// criterion: notifications.SC1\nit('shows new items', () => {});\n",
        )
        code, out, err = self.run_tool("--json", lock=False)
        self.assertEqual(code, 0, err)
        tests = {c["id"]: c["tests"] for c in json.loads(out)["criteria"]}
        self.assertEqual(tests["notifications.SC1"], ["web/src/inbox.test.ts::shows new items"])

    def test_lock_detects_new_renumbered_and_retired_ids(self):
        code, _, err = self.run_tool()
        self.assertEqual(code, 1)
        self.assertIn("criteria.lock.json: unrecorded: notifications.SC1:", err)
        self.assertEqual(self.run_tool("--write-lock")[0], 0)
        self.assertEqual(self.run_tool()[0], 0)
        # Silent renumbering: SC1 now names different text while its test still points at it.
        renumbered = DOC.replace("Users see new notifications.", "Notifications are deduplicated.")
        self.write("docs/goals/notifications.md", renumbered)
        code, _, err = self.run_tool()
        self.assertEqual(code, 1)
        self.assertIn(": changed: notifications.SC1:", err)
        self.write(
            "docs/goals/notifications.md",
            DOC.replace(
                "- **[notifications.SC2]** (pending: delivery worker not built) Notifications retry.\n",
                "",
            ),
        )
        code, _, err = self.run_tool()
        self.assertIn("criteria.lock.json: retired: notifications.SC2:", err)

    def test_changed_lane_skips_unrelated_changes(self):
        self.write("tests/test_notifications.py", "")
        self.assertEqual(self.run_tool("--changed", "src/app.py", lock=False)[0], 0)
        self.assertEqual(
            self.run_tool("--changed", "docs/goals/notifications.md", lock=False)[0], 1
        )

    def test_configuration_errors_exit_2(self):
        self.assertEqual(self.run_tool("--id-pattern", "(", lock=False)[0], 2)
        self.assertEqual(self.run_tool("--id-pattern", "x", lock=False)[0], 2)
        self.write("criteria.json", json.dumps({"unknown": 1}))
        self.assertEqual(self.run_tool("--config", "criteria.json", lock=False)[0], 2)

    def test_custom_section_and_pattern(self):
        self.write("req/spec.md", "## Acceptance\n\n- REQ-1 Works.\n")
        self.write("tests/test_spec.py", 'def test_spec():\n    """Criterion: REQ-1"""\n')
        code, _, err = self.run_tool(
            "--docs",
            "req/*.md",
            "--section",
            "Acceptance",
            "--id-pattern",
            r"(?P<id>REQ-\d+)",
            "--tests",
            "tests/test_spec.py",
            lock=False,
        )
        self.assertEqual(code, 0, err)

    def test_emit_tsf_writes_generated_items_keeps_manual_and_refreshes_policy(self):
        workspace = self.root / "assurance"
        workspace.mkdir()
        (workspace / "CLAIM-001.md").write_text("---\nnormative: true\n---\n\nHand written.\n")
        (workspace / "CRIT-MANUAL.md").write_text("---\nnormative: true\n---\n\nInterview claim.\n")
        policy = workspace / "policy.json"
        policy.write_text(
            json.dumps(
                {
                    "version": 1,
                    "metadata": 0.5,
                    "decisions": {"merge": {"EVAL-001": "sha256:" + "0" * 64}},
                }
            )
        )
        code, out, err = self.run_tool(
            "--emit-tsf", str(workspace), "--policy", str(policy), lock=False
        )
        self.assertEqual(code, 0, err)
        claim = workspace / "CRIT-NOTIFICATIONS_SC1.md"
        leaf = workspace / "CRITEVAL-NOTIFICATIONS_SC1.md"
        self.assertIn("generated-by: delivery-assurance criteria", claim.read_text())
        self.assertIn("tests/test_notifications.py::test_users_see_notifications", leaf.read_text())
        self.assertFalse((workspace / "CRIT-NOTIFICATIONS_SC2.md").exists())  # pending
        self.assertIn(
            "trudag manage create-link CRIT-NOTIFICATIONS_SC1 CRITEVAL-NOTIFICATIONS_SC1", out
        )
        self.assertTrue((workspace / "CRIT-MANUAL.md").exists())
        self.assertEqual(json.loads(policy.read_text())["metadata"], 0.5)
        decisions = json.loads(policy.read_text())["decisions"]["merge"]
        self.assertIn("EVAL-001", decisions)
        first = decisions["CRITEVAL-NOTIFICATIONS_SC1"]
        # Changing a linked test makes the recorded fingerprint stale.
        self.write("tests/test_notifications.py", PY_TEST + "\n# edited\n")
        self.run_tool("--emit-tsf", str(workspace), "--policy", str(policy), lock=False)
        refreshed = json.loads(policy.read_text())["decisions"]["merge"]
        self.assertNotEqual(first, refreshed["CRITEVAL-NOTIFICATIONS_SC1"])
        # A retired criterion removes only its generated items.
        self.write(
            "docs/goals/notifications.md",
            DOC.replace("**[notifications.SC1]**", "**[notifications.SC3]**"),
        )
        self.write("tests/test_notifications.py", PY_TEST.replace("SC1", "SC3"))
        code, out, err = self.run_tool("--emit-tsf", str(workspace), lock=False)
        self.assertEqual(code, 0, err)
        self.assertFalse(claim.exists())
        self.assertIn("trudag manage remove-item CRIT-NOTIFICATIONS_SC1", out)
        self.assertTrue((workspace / "CRIT-MANUAL.md").exists())

    def test_emit_preserves_high_precision_policy_metadata(self):
        workspace = self.root / "assurance"
        policy = self.root / "policy.json"
        value = "0.123456789012345678901"
        policy.write_text('{"version":1,"decisions":{},"metadata":' + value + "}")
        code, _, err = self.run_tool(
            "--emit-tsf", str(workspace), "--policy", str(policy), lock=False
        )
        self.assertEqual(code, 0, err)
        self.assertIn(value, policy.read_text())

    def test_emit_refuses_to_overwrite_manual_item(self):
        workspace = self.root / "assurance"
        workspace.mkdir()
        (workspace / "CRIT-NOTIFICATIONS_SC1.md").write_text(
            "---\nnormative: true\n---\n\nManual.\n"
        )
        self.assertEqual(self.run_tool("--emit-tsf", str(workspace), lock=False)[0], 2)

    # --- evidence manifest and decisions ---------------------------------------------------

    MANIFEST = """version: 1
checks:
  - id: make-check  # the whole local gate
    kind: gate
    command: make check
    lane: merge
    proves: [notifications.SC1]
  - id: smoke
    kind: smoke
    command: make release-smoke
    lane: pre-release
    proves:
      - notifications.SC1
"""

    def test_a_declared_check_links_a_criterion(self):
        self.write("tests/test_notifications.py", "")
        self.write("assurance/evidence.yaml", self.MANIFEST)
        code, out, err = self.run_tool("--json", lock=False)
        self.assertEqual(code, 0, err)
        checks = {c["id"]: c["checks"] for c in json.loads(out)["criteria"]}
        self.assertEqual(checks["notifications.SC1"], ["make-check", "smoke"])

    def test_json_manifest_and_custom_path(self):
        self.write("tests/test_notifications.py", "")
        manifest = {
            "version": 1,
            "checks": [
                {
                    "id": "g",
                    "kind": "ci-check",
                    "command": "x",
                    "lane": "push",
                    "proves": ["notifications.SC1"],
                }
            ],
        }
        self.write("ev.json", json.dumps(manifest))
        self.assertEqual(self.run_tool("--evidence", "ev.json", lock=False)[0], 0)

    def test_manifest_rules(self):
        bad = self.MANIFEST.replace("[notifications.SC1]", "[notifications.SC8]").replace(
            "kind: smoke", "kind: manual"
        )
        bad += "  - id: make-check\n    kind: gate\n    command: make\n    lane: merge\n    proves: [notifications.SC1]\n"
        bad += "  - id: half\n    kind: gate\n"
        self.write("assurance/evidence.yaml", bad)
        code, _, err = self.run_tool(lock=False)
        self.assertEqual(code, 1)
        for finding in (
            "unknown-id: notifications.SC8",
            "check-kind: smoke",
            "duplicate-check: make-check",
            "check-incomplete: half",
        ):
            self.assertIn(f"assurance/evidence.yaml: {finding}:", err)

    def test_malformed_manifest_exits_2(self):
        self.write("assurance/evidence.yaml", "checks:\n  id: no-dash\n")
        self.assertEqual(self.run_tool(lock=False)[0], 2)

    def test_decision_settles_a_criterion_when_its_record_exists(self):
        self.write("tests/test_notifications.py", "")
        self.write("docs/decisions/0001.md", "Approved.\n")
        doc = DOC.replace(
            "**[notifications.SC1]**",
            "**[notifications.SC1]** (decision: Brenn, 2026-11-28, docs/decisions/0001.md)",
        )
        self.write("docs/goals/notifications.md", doc)
        code, out, err = self.run_tool("--json", lock=False)
        self.assertEqual(code, 0, err)
        decision = {c["id"]: c["decision"] for c in json.loads(out)["criteria"]}[
            "notifications.SC1"
        ]
        self.assertEqual(
            decision,
            {"approver": "Brenn", "date": "2026-11-28", "record": "docs/decisions/0001.md"},
        )
        url = DOC.replace(
            "**[notifications.SC1]**",
            "**[notifications.SC1]** (decision: Brenn, 2026-11-28, https://github.com/o/r/pull/1)",
        )
        self.write("docs/goals/notifications.md", url)
        self.assertEqual(self.run_tool(lock=False)[0], 0)

    def test_decision_needs_all_fields_and_an_existing_record(self):
        self.write("tests/test_notifications.py", "")
        for body, finding in (
            ("Brenn, 2026-11-28, docs/missing.md", "decision-record-missing"),
            ("Brenn, yesterday, docs/missing.md", "decision-incomplete"),
            ("", "decision-incomplete"),
        ):
            marker = f"(decision: {body})" if body else "(decision)"
            self.write(
                "docs/goals/notifications.md",
                DOC.replace("**[notifications.SC1]**", f"**[notifications.SC1]** {marker}"),
            )
            self.assert_finding(finding, "notifications.SC1")

    def test_emit_tsf_for_checks_and_recorded_results(self):
        self.write("tests/test_notifications.py", "")
        self.write("assurance/evidence.yaml", self.MANIFEST)
        workspace = self.root / "tsf"
        code, _, err = self.run_tool("--emit-tsf", str(workspace), lock=False)
        self.assertEqual(code, 0, err)
        leaf = (workspace / "CRITEVAL-NOTIFICATIONS_SC1.md").read_text()
        self.assertIn("type: criterion_evidence", leaf)
        self.assertIn('command: "make check"', leaf)
        self.assertIn("assurance/results/make-check.json", leaf)
        report = scan(Config(root=self.root, lock=None))
        check = report.checks["make-check"]
        self.assertEqual(
            check_result(self.root, "assurance/results", check, "abc"), "incomplete"
        )  # absent
        self.write("logs/check.log", "all green\n")
        code, _, err = self.run_tool(
            "--record-check",
            "make-check",
            "--candidate",
            "abc",
            "--exit-code",
            "0",
            "--log",
            str(self.root / "logs/check.log"),
            lock=False,
        )
        self.assertEqual(code, 0, err)
        self.assertEqual(check_result(self.root, "assurance/results", check, "abc"), "pass")
        self.assertEqual(
            check_result(self.root, "assurance/results", check, "def"), "incomplete"
        )  # other candidate
        self.write("logs/check.log", "edited\n")
        self.assertEqual(
            check_result(self.root, "assurance/results", check, "abc"), "incomplete"
        )  # log changed
        self.run_tool(
            "--record-check",
            "make-check",
            "--candidate",
            "abc",
            "--exit-code",
            "2",
            "--log",
            str(self.root / "logs/check.log"),
            lock=False,
        )
        self.assertEqual(check_result(self.root, "assurance/results", check, "abc"), "fail")
        changed = scan(Config(root=self.root, lock=None))
        self.write("assurance/evidence.yaml", self.MANIFEST.replace("make check", "make check-all"))
        changed = scan(Config(root=self.root, lock=None)).checks["make-check"]
        self.assertEqual(
            check_result(self.root, "assurance/results", changed, "abc"), "incomplete"
        )  # declaration moved
        self.assertEqual(
            self.run_tool(
                "--record-check",
                "nope",
                "--candidate",
                "a",
                "--exit-code",
                "0",
                "--log",
                str(self.root / "logs/check.log"),
                lock=False,
            )[0],
            2,
        )

    def test_scan_is_fast(self):
        for index in range(300):
            self.write(f"tests/test_bulk_{index}.py", PY_TEST * 20)
        start = time.perf_counter()
        self.run_tool(lock=False)
        self.assertLess(time.perf_counter() - start, 1.0)


if __name__ == "__main__":
    unittest.main()
