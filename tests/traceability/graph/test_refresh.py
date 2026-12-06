"""Refresh one gated criterion after its test changed (dat-prd.3).

The command re-emits the evaluation like ``criteria --from-test``, prints the trudag review
commands and the policy delta, changes the policy only with --write, and reports whether the
runner must be re-approved.
"""

import contextlib
import io
import json
import sys
import tempfile
import textwrap
import unittest
from pathlib import Path

from delivery_assurance.main import main
from delivery_assurance.platform.digests import input_digest

LEAF = "CRITEVAL-IMPORTER_SC1"
CLAIM = "CRIT-IMPORTER_SC1"
NODE = "tests/test_importer.py::test_rollback"

FAKE_TRUDAG = textwrap.dedent(
    """\
    import json, os, sys
    state_path = ".fake-graph.json"
    state = json.load(open(state_path)) if os.path.exists(state_path) else {"items": [], "links": []}
    args = sys.argv[2:]
    def save():
        json.dump(state, open(state_path, "w"))
    if args[0] == "show-item" and args[1] == "--path":
        print(os.path.realpath(args[2] + ".md"))
    elif args[0] == "show-item":
        if args[1] not in state["items"]:
            sys.stderr.write(f"Cannot get non-existent item {args[1]}\\n")
            sys.exit(1)
    elif args[0] == "add-item":
        state["items"].append(args[1].removesuffix(".md")); save()
    elif args[0] == "show-link":
        linked = [args[1], args[2]] in state["links"]
        print(f"{args[1]} -> {args[2]} => {'LINKED' if linked else 'UNLINKED'}")
    elif args[0] == "create-link":
        state["links"].append([args[1], args[2]]); save()
    else:
        sys.exit(3)
    """
)


class RefreshTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.workspace = self.root / "graph"
        self.workspace.mkdir()
        (self.workspace / ".dotstop.dot").write_text("digraph {}\n")
        self.trudag = self.root / "trudag"
        self.trudag.write_text(f"#!{sys.executable}\n{FAKE_TRUDAG}")
        self.trudag.chmod(0o755)
        self.policy = self.root / "policy.json"
        self.write(
            "docs/goals/importer.md", "## Success criteria\n\n- **[importer.SC1]** Atomic.\n"
        )
        self.write_test("assert True")

    def write(self, name, text):
        path = self.root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)
        return path

    def write_test(self, body, extra=""):
        self.write(
            "tests/test_importer.py",
            f'import pytest\n@pytest.mark.criterion("importer.SC1")\n'
            f"def test_rollback():\n    {body}\n{extra}",
        )

    def refresh(self, *extra):
        argv = [
            "refresh",
            "importer.SC1",
            "--root",
            str(self.root),
            "--workspace",
            str(self.workspace),
            "--policy",
            str(self.policy),
            "--decision",
            "merge",
            "--trudag",
            str(self.trudag),
            *extra,
        ]
        stdout, stderr = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(stdout), contextlib.redirect_stderr(stderr):
            status = main(argv)
        return status, stdout.getvalue(), stderr.getvalue()

    def policy_entries(self):
        return json.loads(self.policy.read_text())["decisions"]["merge"]

    def test_first_refresh_registers_items_and_previews_without_touching_the_policy(self):
        status, out, err = self.refresh()
        self.assertEqual((status, err), (1, ""))
        lines = out.splitlines()
        self.assertIn(f"# test {NODE}", lines)
        self.assertIn(f"trudag manage set-item {CLAIM}", lines)
        self.assertIn(f"trudag manage set-item {LEAF}", lines)
        self.assertIn(f"trudag manage set-link {CLAIM} {LEAF}", lines)
        self.assertIn(f"# policy {LEAF} fingerprint absent -> sha256:", out)
        self.assertIn("(preview, rerun with --write)", out)
        self.assertFalse(self.policy.exists())
        self.assertIn("type: pytest_evidence", (self.workspace / f"{LEAF}.md").read_text())

    def test_no_change_exits_zero(self):
        self.assertEqual(self.refresh("--write")[0], 1)
        status, out, err = self.refresh()
        self.assertEqual((status, err), (0, ""))
        self.assertIn("# graph items unchanged", out)
        self.assertIn(f"# policy {LEAF} fingerprint unchanged: sha256:", out)
        self.assertNotIn("trudag manage", out)

    def test_changed_test_prints_review_commands_and_delta_and_previews_by_default(self):
        self.policy.write_text(json.dumps({"version": 1, "decisions": {"merge": {"OTHER": "x"}}}))
        self.refresh("--write")
        old = self.policy_entries()[LEAF]
        before = self.policy.read_bytes()
        self.write_test("assert 1 + 1 == 2")
        status, out, _ = self.refresh()
        self.assertEqual(status, 1)
        lines = out.splitlines()
        self.assertIn(f"trudag manage set-item {LEAF}", lines)
        self.assertNotIn(f"trudag manage set-item {CLAIM}", lines)
        self.assertIn(f"trudag manage set-link {CLAIM} {LEAF}", lines)
        self.assertIn(f"# policy {LEAF} fingerprint {old} -> sha256:", out)
        self.assertEqual(self.policy.read_bytes(), before)

    def test_write_updates_only_the_refreshed_entry(self):
        self.policy.write_text(json.dumps({"version": 1, "decisions": {"merge": {"OTHER": "x"}}}))
        self.refresh("--write")
        old = self.policy_entries()[LEAF]
        self.write_test("assert 1 + 1 == 2")
        status, out, _ = self.refresh("--write")
        self.assertEqual(status, 1)
        entries = self.policy_entries()
        self.assertNotEqual(entries[LEAF], old)
        self.assertEqual(entries["OTHER"], "x")
        self.assertIn(f"-> {entries[LEAF]} (written)", out)
        self.assertEqual(self.refresh()[0], 0)

    def test_ambiguous_link_requires_test(self):
        self.write_test(
            "assert True",
            '@pytest.mark.criterion("importer.SC1")\ndef test_second():\n    assert True\n',
        )
        status, out, err = self.refresh()
        self.assertEqual((status, out), (2, ""))
        self.assertIn("importer.SC1 links 2 tests; choose one with --test", err)
        status, out, _ = self.refresh("--test", "tests/test_importer.py::test_second")
        self.assertEqual(status, 1)
        self.assertIn("# test tests/test_importer.py::test_second", out)

    def test_invalid_inputs_are_errors(self):
        self.policy.write_text(json.dumps({"version": 1, "decisions": {"merge": {LEAF: {}}}}))
        status, _, err = self.refresh()
        self.assertEqual(status, 2)
        self.assertIn("is not a version 1 fingerprint", err)
        self.policy.write_text(json.dumps({"version": 2, "decisions": {}}))
        self.assertEqual(self.refresh()[0], 2)
        self.policy.unlink()
        self.assertEqual(self.refresh("--test", "tests/test_importer.py::test_nothing")[0], 2)
        (self.workspace / ".dotstop.dot").unlink()
        status, _, err = self.refresh()
        self.assertEqual(status, 2)
        self.assertIn("initialize the TruDAG graph", err)
        stderr = io.StringIO()
        with contextlib.redirect_stderr(stderr):
            status = main(["refresh", "unknown.SC9", "--workspace", ".", "--policy", "p",
                           "--decision", "merge", "--root", str(self.root)])  # fmt: skip
        self.assertEqual(status, 2)
        self.assertIn("expected an active criterion", stderr.getvalue())

    def runner_spec(self, inputs):
        spec = self.root / "runner.json"
        spec.write_text(
            json.dumps(
                {"harness_inputs": inputs, "harness_digest": input_digest(self.root, tuple(inputs))}
            )
        )
        return spec

    def test_runner_reports_a_changed_harness_input(self):
        spec = self.runner_spec(["tests/test_importer.py"])
        self.refresh("--write")
        status, out, _ = self.refresh("--runner", str(spec))
        self.assertEqual(status, 0)
        self.assertIn("# runner: harness unchanged", out)
        self.write_test("assert 1 + 1 == 2")
        self.refresh("--write")
        status, out, _ = self.refresh("--runner", str(spec))
        self.assertEqual(status, 1)
        self.assertIn("the harness digest changed; re-approve it with pytest-evidence init", out)
        self.assertNotIn("not an approved harness input", out)

    def test_runner_reports_a_test_outside_the_harness(self):
        self.write("tests/helper.py", "VALUE = 1\n")
        spec = self.runner_spec(["tests/helper.py"])
        self.refresh("--write")
        status, out, _ = self.refresh("--runner", str(spec))
        self.assertEqual(status, 1)
        self.assertIn("is not an approved harness input; add it with --harness", out)
        self.assertNotIn("harness digest changed", out)

    def test_invalid_runner_specification_is_an_error(self):
        spec = self.write("runner.json", json.dumps({"harness_inputs": [], "harness_digest": "x"}))
        status, _, err = self.refresh("--runner", str(spec))
        self.assertEqual(status, 2)
        self.assertIn("nonempty harness input list", err)


if __name__ == "__main__":
    unittest.main()
