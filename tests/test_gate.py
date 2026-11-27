"""Exercise the CLI's exit codes, scoped result checks and tool isolation."""

import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import time
import unittest

from examples import demo

ROOT = Path(__file__).resolve().parents[1]
FINGERPRINT = "sha256:" + "a" * 64
CANDIDATE = "build-421"
ENVIRONMENT = "runner-v2"

TOOL = '''
import json
import os
from pathlib import Path
import sys

fixture = json.loads(Path("fixture.json").read_text())
command = sys.argv[1:]
if command[:2] == ["manage", "lint"]:
    assert command == ["manage", "lint", "--fail-on-error"]
    print("raw lint output")
    sys.exit(fixture["lint_exit"])
assert command[:3] == ["score", "--validate", "--dump"]
print("raw score output", flush=True)
print("raw validator diagnostics", file=sys.stderr)
dump = fixture["dump"]
if dump is not None:
    Path(command[3]).write_text(dump)
results = os.environ["DELIVERY_ASSURANCE_RESULTS_FILE"]
if fixture["results"] is not None:
    Path(results).write_text(fixture["results"])
sys.exit(fixture["score_exit"])
'''


def score(ident, value, origin="Validator with References"):
    return {"id": ident, "score": value, "origin": origin}


def receipt(ident, outcome, **overrides):
    return {
        "id": ident,
        "outcome": outcome,
        "candidate": CANDIDATE,
        "environment": ENVIRONMENT,
        "fingerprint": FINGERPRINT,
        "evidence": "artifact://demo/check.json",
        **overrides,
    }


class GateTests(unittest.TestCase):
    def setUp(self):
        root = tempfile.TemporaryDirectory()
        self.addCleanup(root.cleanup)
        self.root = Path(root.name)
        self.logs = self.root / "logs"
        self.trudag = self.root / "trudag"
        self.trudag.write_text(f"#!{sys.executable}\n{TOOL}")
        self.trudag.chmod(0o700)
        self.policy = self.root / "policy.json"
        self.write_policy("EVAL-002", "EVAL-001")

    def write_policy(self, *ids):
        data = {"version": 1, "decisions": {"merge": {ident: FINGERPRINT for ident in ids}}}
        self.policy.write_text(json.dumps(data))

    def gate(self, scores=(), results=(), lint_exit=0, score_exit=0, *, dump=None, decision="merge", timeout="300"):
        fixture = {
            "dump": json.dumps({"scores": scores}) if dump is None else dump,
            "results": None if results is None else "".join(json.dumps(row) + "\n" for row in results),
            "lint_exit": lint_exit,
            "score_exit": score_exit,
        }
        (self.root / "fixture.json").write_text(json.dumps(fixture))
        return subprocess.run(
            [
                sys.executable, str(ROOT / "delivery_assurance.py"),
                "--workspace", str(self.root), "--policy", str(self.policy),
                "--decision", decision, "--candidate", CANDIDATE,
                "--environment", ENVIRONMENT, "--log-dir", str(self.logs),
                "--trudag", str(self.trudag), "--timeout", timeout,
            ],
            capture_output=True, text=True, check=False,
        )

    def assert_status(self, result, status):
        self.assertEqual(result.returncode, status, result.stderr)
        self.assertEqual(result.stdout, "")

    def test_unrepresentable_timeout_is_incomplete(self):
        result = self.gate(timeout="1" * 400)
        self.assert_status(result, 2)
        self.assertIn("expected seconds", result.stderr)

    @unittest.skipUnless(os.name == "posix", "requires POSIX process groups")
    def test_timeout_stops_validator_children(self):
        marker = self.root / "marker"
        child = f"import time; from pathlib import Path; time.sleep(2); Path({str(marker)!r}).touch()"
        self.trudag.write_text(f"#!{sys.executable}\nimport subprocess, sys, time\n"
                              f"subprocess.Popen([sys.executable, '-c', {child!r}])\ntime.sleep(10)\n")
        result = self.gate(timeout="1")
        self.assert_status(result, 2)
        self.assertIn("exceeded 1s", result.stderr)
        time.sleep(1.3)
        self.assertFalse(marker.exists())

    def test_demo_fingerprint_covers_validator_and_statement(self):
        workspace = self.root / "demo"
        shutil.copytree(ROOT / "examples" / "tsf", workspace)
        original = demo.fingerprint(workspace)
        for relative in (".dotstop_extensions/validators.py", f"{demo.IDENT}.md"):
            with self.subTest(relative=relative):
                path = workspace / relative
                text = path.read_text()
                path.write_text(text + "\n")
                self.assertNotEqual(demo.fingerprint(workspace), original)
                path.write_text(text)

    def test_pass_is_quiet_and_preserves_dumps_and_raw_outputs(self):
        result = self.gate(
            [score("EVAL-002", 1), score("EVAL-001", 1), score("CLAIM-001", 0, "Missing")],
            [receipt("EVAL-002", "pass"), receipt("EVAL-001", "pass")],
        )
        self.assert_status(result, 0)
        self.assertEqual(result.stderr, "")
        run, = self.logs.iterdir()
        self.assertEqual((run / "lint.log").read_text(), "raw lint output\n")
        self.assertEqual((run / "score.log").read_text(), "raw score output\nraw validator diagnostics\n")
        self.assertTrue((run / "scores.json").is_file())
        self.assertTrue((run / "results.jsonl").is_file())

    def test_verified_failure_takes_precedence_and_findings_follow_stable_ids(self):
        result = self.gate(
            [score("EVAL-002", 0), score("EVAL-001", 0)],
            [receipt("EVAL-002", "fail")],
        )
        self.assert_status(result, 1)
        missing, failed = result.stderr.splitlines()
        self.assertIn("EVAL-001 incomplete - missing validator result", missing)
        self.assertIn("EVAL-002 contradiction - verified evaluation failed", failed)
        self.assertIn("artifact://demo/check.json", failed)
        self.assertIn("score.log", failed)

    def test_zero_score_without_completed_result_is_incomplete(self):
        self.write_policy("EVAL-001")
        result = self.gate([score("EVAL-001", 0)], results=None)
        self.assert_status(result, 2)
        self.assertIn("missing validator result", result.stderr)

    def test_mismatched_scope_is_incomplete_even_with_zero_score(self):
        self.write_policy("EVAL-001")
        result = self.gate(
            [score("EVAL-001", 0)],
            [receipt("EVAL-001", "fail", candidate="other-build", environment="other-runner",
                     fingerprint="sha256:" + "b" * 64)],
        )
        self.assert_status(result, 2)
        self.assertIn("stale or mismatched evidence scope (candidate, fingerprint, environment)", result.stderr)

    def test_incomplete_receipts_and_inconsistent_scores_block(self):
        self.write_policy("EVAL-001")
        cases = [
            ([score("EVAL-001", 0)], "skipped", "evaluation skipped"),
            ([score("EVAL-001", 0)], "incomplete", "evaluation incomplete"),
            ([score("EVAL-001", 0)], "pass", "disagrees with verified pass"),
            ([score("EVAL-001", 1)], "fail", "disagrees with verified fail"),
            ([score("EVAL-001", True)], "pass", "disagrees with verified pass"),
            ([score("EVAL-001", 1, "Derived from supporting Statements")], "pass", "expected a direct"),
            ([], "pass", "missing trudag score"),
        ]
        for scores, outcome, message in cases:
            with self.subTest(message=message):
                result = self.gate(scores, [receipt("EVAL-001", outcome)])
                self.assert_status(result, 2)
                self.assertIn(message, result.stderr)

    def test_duplicate_score_and_result_are_rejected(self):
        self.write_policy("EVAL-001")
        result = self.gate([score("EVAL-001", 1)] * 2, [receipt("EVAL-001", "pass")] * 2)
        self.assert_status(result, 2)
        self.assertIn("duplicate validator results, duplicate trudag scores", result.stderr)

    def test_invalid_or_unknown_policy_does_not_run_the_tool(self):
        self.write_policy()
        self.assert_status(self.gate(), 2)
        self.policy.write_text('{"version": 1, "version": 1}')
        self.assert_status(self.gate(), 2)
        self.assertFalse(self.logs.exists())

    def test_strict_lint_nonzero_prevents_scoring(self):
        result = self.gate(lint_exit=2)
        self.assert_status(result, 2)
        self.assertIn("@gate incomplete - trudag manage lint exited 2", result.stderr)
        run, = self.logs.iterdir()
        self.assertFalse((run / "score.log").exists())

    def test_scoring_process_error_overrides_partial_emitted_results(self):
        self.write_policy("EVAL-001")
        result = self.gate([score("EVAL-001", 0)], [receipt("EVAL-001", "fail")], score_exit=1)
        self.assert_status(result, 2)
        self.assertIn("@gate incomplete - trudag score exited 1", result.stderr)

    def test_malformed_score_dump_is_incomplete(self):
        result = self.gate(dump='{"scores": [{"id":"EVAL-001","score":NaN}]}')
        self.assert_status(result, 2)
        self.assertIn("invalid JSON in trudag score dump", result.stderr)

    def test_each_run_uses_a_fresh_result_path(self):
        self.write_policy("EVAL-001")
        self.assert_status(self.gate([score("EVAL-001", 1)], [receipt("EVAL-001", "pass")]), 0)
        result = self.gate([score("EVAL-001", 1)], results=None)
        self.assert_status(result, 2)
        self.assertEqual(len(list(self.logs.iterdir())), 2)


if __name__ == "__main__":
    unittest.main()
