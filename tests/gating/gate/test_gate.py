"""Exercise the CLI's exit codes, scoped result checks and tool isolation."""

import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path

from delivery_assurance.gating.policy.policy_domain import (
    obligation_fingerprint,
    valid_verification,
)
from examples import demo, lease_model

ROOT = Path(__file__).resolve().parents[3]
FINGERPRINT = "sha256:" + "a" * 64
CANDIDATE = "build-421"
ENVIRONMENT = "runner-v2"

TOOL = """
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
print(fixture.get("stderr", "raw validator diagnostics"), file=sys.stderr)
dump = fixture["dump"]
if dump is not None:
    Path(command[3]).write_text(dump)
results = os.environ["DELIVERY_ASSURANCE_RESULTS_FILE"]
if fixture["results"] is not None:
    Path(results).write_text(fixture["results"])
sys.exit(fixture["score_exit"])
"""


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


class GateCase(unittest.TestCase):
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
        data = {"version": 1, "decisions": {"merge": dict.fromkeys(ids, FINGERPRINT)}}
        self.policy.write_text(json.dumps(data))

    def gate(  # noqa: PLR0913
        self,
        scores=(),
        results=(),
        lint_exit=0,
        score_exit=0,
        *,
        dump=None,
        decision="merge",
        timeout="300",
        scope_flags=(),
        stderr=None,
    ):
        fixture = {
            "dump": json.dumps({"scores": scores}) if dump is None else dump,
            "results": None
            if results is None
            else "".join(json.dumps(row) + "\n" for row in results),
            "lint_exit": lint_exit,
            "score_exit": score_exit,
        }
        if stderr is not None:
            fixture["stderr"] = stderr
        (self.root / "fixture.json").write_text(json.dumps(fixture))
        return subprocess.run(
            [
                sys.executable,
                "-m",
                "delivery_assurance",
                "--workspace",
                str(self.root),
                "--policy",
                str(self.policy),
                "--decision",
                decision,
                "--candidate",
                CANDIDATE,
                "--environment",
                ENVIRONMENT,
                "--log-dir",
                str(self.logs),
                "--trudag",
                str(self.trudag),
                "--timeout",
                timeout,
                *scope_flags,
            ],
            capture_output=True,
            text=True,
            check=False,
        )

    def assert_status(self, result, status):
        self.assertEqual(result.returncode, status, result.stderr)
        self.assertEqual(result.stdout, "")


class GateTests(GateCase):
    def test_unrepresentable_timeout_is_incomplete(self):
        result = self.gate(timeout="1" * 400)
        self.assert_status(result, 2)
        self.assertIn("expected seconds", result.stderr)

    @unittest.skipUnless(os.name == "posix", "requires POSIX process groups")
    def test_timeout_stops_validator_children(self):
        marker = self.root / "marker"
        child = (
            f"import time; from pathlib import Path; time.sleep(2); Path({str(marker)!r}).touch()"
        )
        self.trudag.write_text(
            f"#!{sys.executable}\nimport subprocess, sys, time\n"
            f"subprocess.Popen([sys.executable, '-c', {child!r}])\ntime.sleep(10)\n"
        )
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
        (run,) = self.logs.iterdir()
        self.assertEqual((run / "lint.log").read_text(), "raw lint output\n")
        self.assertEqual(
            (run / "score.log").read_text(), "raw score output\nraw validator diagnostics\n"
        )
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
            [
                receipt(
                    "EVAL-001",
                    "fail",
                    candidate="other-build",
                    environment="other-runner",
                    fingerprint="sha256:" + "b" * 64,
                )
            ],
        )
        self.assert_status(result, 2)
        self.assertIn(
            "stale or mismatched evidence scope (candidate, fingerprint, environment)",
            result.stderr,
        )

    def test_incomplete_receipts_and_inconsistent_scores_block(self):
        self.write_policy("EVAL-001")
        cases = [
            ([score("EVAL-001", 0)], "skipped", "evaluation skipped"),
            ([score("EVAL-001", 0)], "incomplete", "evaluation incomplete"),
            ([score("EVAL-001", 0)], "pass", "disagrees with verified pass"),
            ([score("EVAL-001", 1)], "fail", "disagrees with verified fail"),
            ([score("EVAL-001", value=True)], "pass", "disagrees with verified pass"),
            (
                [score("EVAL-001", 1, "Derived from supporting Statements")],
                "pass",
                "expected a direct",
            ),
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

    def test_versioned_obligation_rejects_stale_evidence(self):
        ident = "EVAL-001"
        definition = {
            "property": "import-atomicity@1",
            "assumptions": ["atomic-storage@1"],
            "subject": "importer@1",
            "verifier": "transaction-test@1",
            "configuration": FINGERPRINT,
            "evaluation": FINGERPRINT,
        }
        policy = {"version": 2, "decisions": {"merge": {ident: definition}}}
        self.policy.write_text(json.dumps(policy))
        scores = [score(ident, 1)]
        results = [receipt(ident, "pass", fingerprint=obligation_fingerprint(ident, definition))]
        self.assert_status(self.gate(scores, results), 0)
        for field in definition:
            with self.subTest(field=field):
                update = {
                    "assumptions": ["atomic-storage@2"],
                    "configuration": "sha256:" + "f" * 64,
                    "evaluation": "sha256:" + "f" * 64,
                }.get(field, "different@2")
                policy["decisions"]["merge"][ident] = {**definition, field: update}
                self.policy.write_text(json.dumps(policy))
                result = self.gate(scores, results)
                self.assert_status(result, 2)
                self.assertIn("stale or mismatched evidence scope (fingerprint)", result.stderr)

    def test_invalid_obligation_blocks_before_running_trudag(self):
        policy = {"version": 2, "decisions": {"merge": {"EVAL-001": {"property": "atomicity@1"}}}}
        self.policy.write_text(json.dumps(policy))
        result = self.gate()
        self.assert_status(result, 2)
        self.assertIn("invalid verification obligation 'EVAL-001'", result.stderr)
        self.assertFalse(self.logs.exists())

    def test_verification_scope_requires_the_approved_evidence_kind(self):
        ident = "EVAL-001"
        proof = {"kind": "implementation-proof", "obligations": ["rollback"], "assumptions": []}
        definition = {
            "property": "import-atomicity@1",
            "assumptions": [],
            "subject": "importer@1",
            "verifier": "proof-verifier@1",
            "configuration": FINGERPRINT,
            "evaluation": FINGERPRINT,
            "verification": proof,
        }
        self.policy.write_text(
            json.dumps({"version": 2, "decisions": {"merge": {ident: definition}}})
        )
        fingerprint = obligation_fingerprint(ident, definition)
        for observed, outcome, status in (
            (proof, "pass", 0),
            (proof, "fail", 1),
            (proof, "incomplete", 2),
            ({"kind": "bounded-model", "bounds": {"workers": 2}}, "pass", 2),
            ({**proof, "obligations": []}, "pass", 2),
        ):
            with self.subTest(observed=observed, outcome=outcome):
                result = self.gate(
                    [score(ident, int(outcome == "pass"))],
                    [receipt(ident, outcome, fingerprint=fingerprint, verification=observed)],
                )
                self.assert_status(result, status)

    def test_verification_scope_shapes(self):
        for scope, valid in (
            ({"kind": "test", "test": "test_importer.py::test_rollback"}, True),
            ({"kind": "test", "test": "  "}, False),
            ({"kind": "bounded-model", "bounds": {"workers": 2}}, True),
            ({"kind": "bounded-model", "bounds": {"workers": True}}, False),
            ({"kind": "unknown"}, False),
            ([], False),
        ):
            with self.subTest(scope=scope):
                self.assertEqual(valid_verification(scope), valid)

    def test_release_artifact_and_runner_pins_are_required_for_bound_evidence(self):
        ident = "EVAL-001"
        self.write_policy(ident)
        artifact = "sha256:" + "b" * 64
        runner = "sha256:" + "c" * 64
        scores = [score(ident, 1)]
        results = [receipt(ident, "pass", artifact=artifact, runner_digest=runner)]
        pins = ("--artifact-digest", artifact, "--runner-digest", runner)
        self.assert_status(self.gate(scores, results, scope_flags=pins), 0)
        for flags, field in (
            ((), "artifact, runner_digest"),
            ((*pins[:2], "--runner-digest", artifact), "runner_digest"),
            (("--artifact-digest", runner, *pins[2:]), "artifact"),
            (("--runner-digest", "invalid"), "expected a SHA-256 digest"),
        ):
            result = self.gate(scores, results, scope_flags=flags)
            self.assert_status(result, 2)
            self.assertIn(field, result.stderr)

    def test_bounded_lease_check_reports_a_real_counterexample(self):
        ident = "EVAL-001"
        workers = 2
        verification = {"kind": "bounded-model", "bounds": {"workers": workers}}
        definition = {
            "property": "expired-worker-cannot-commit@1",
            "assumptions": ["worker-lease-is-granted-once@1"],
            "subject": "lease-model@1",
            "verifier": "exhaustive-search@1",
            "configuration": FINGERPRINT,
            "evaluation": FINGERPRINT,
            "verification": verification,
        }
        self.policy.write_text(
            json.dumps({"version": 2, "decisions": {"merge": {ident: definition}}})
        )
        fingerprint = obligation_fingerprint(ident, definition)
        for enforce, expected in ((True, 0), (False, 1)):
            with self.subTest(enforce=enforce):
                trace = lease_model.find_counterexample(workers, enforce_lease=enforce)
                self.assertEqual(trace is None, enforce)
                observed = "pass" if trace is None else "fail"
                self.assert_status(
                    self.gate(
                        [score(ident, int(trace is None))],
                        [
                            receipt(
                                ident, observed, fingerprint=fingerprint, verification=verification
                            )
                        ],
                    ),
                    expected,
                )

    def test_strict_lint_nonzero_prevents_scoring(self):
        result = self.gate(lint_exit=2)
        self.assert_status(result, 2)
        self.assertIn("@gate incomplete - trudag manage lint exited 2", result.stderr)
        (run,) = self.logs.iterdir()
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

    def test_missing_result_quotes_the_last_scoring_error(self):
        self.write_policy("EVAL-001")
        result = self.gate(
            [score("EVAL-001", 0)],
            [],
            stderr="ERROR: Cannot find a validator function for type pytest_evidence",
        )
        self.assert_status(result, 2)
        self.assertIn(
            "missing validator result (last scoring error: ERROR: Cannot find a validator",
            result.stderr,
        )

    def test_unknown_command_is_named(self):
        result = subprocess.run(
            [sys.executable, "-m", "delivery_assurance", "polcy-diff"],
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(result.returncode, 2)
        self.assertIn("unknown command 'polcy-diff'", result.stderr)

    def test_each_run_uses_a_fresh_result_path(self):
        self.write_policy("EVAL-001")
        self.assert_status(self.gate([score("EVAL-001", 1)], [receipt("EVAL-001", "pass")]), 0)
        result = self.gate([score("EVAL-001", 1)], results=None)
        self.assert_status(result, 2)
        self.assertEqual(len(list(self.logs.iterdir())), 2)


if __name__ == "__main__":
    unittest.main()
