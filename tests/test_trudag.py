"""Integration checks with the released Eclipse TSF CLI."""

import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest

from examples import demo

TRUDAG = shutil.which(os.environ.get("TRUDAG_TEST_CLI", "trudag"))
if "TRUDAG_TEST_CLI" in os.environ and not TRUDAG:
    raise RuntimeError("TRUDAG_TEST_CLI does not name an executable")


@unittest.skipUnless(TRUDAG, "install trudag or set TRUDAG_TEST_CLI to run integration")
class TrudagTests(unittest.TestCase):
    def test_pass_contradiction_and_stale_evidence_even_after_relink(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            workspace = root / "workspace"
            policy = root / "policy.json"
            command = demo.gate_command(workspace, policy, root / "logs", TRUDAG)

            def gate(status, diagnostic=""):
                result = subprocess.run(command, check=False, capture_output=True, text=True)
                self.assertEqual(result.returncode, status, result.stderr)
                self.assertEqual(result.stdout, "")
                if diagnostic:
                    self.assertIn(diagnostic, result.stderr)
                else:
                    self.assertEqual(result.stderr, "")

            demo.setup(workspace, TRUDAG)
            original = demo.fingerprint(workspace)
            demo.write_policy(policy, original)
            demo.write_receipt(workspace, "pass", original)
            gate(0)
            demo.write_receipt(workspace, "fail", original)
            gate(1, "EVAL-001 contradiction")
            (workspace / "verified-receipt.json").unlink()
            gate(2, "missing validator result")
            demo.write_receipt(workspace, "fail", original)

            statement = workspace / f"{demo.IDENT}.md"
            statement.write_text(statement.read_text() + "\nObserve readiness twice.\n")
            definition = workspace / "check-definition.txt"
            definition.write_text(definition.read_text() + "Probe twice.\n")
            updated = demo.fingerprint(workspace)
            demo.write_policy(policy, updated)
            gate(2, "trudag manage lint exited 2")

            demo.run(workspace, TRUDAG, "manage", "set-item", demo.IDENT)
            demo.run(workspace, TRUDAG, "manage", "set-link", demo.CLAIM, demo.IDENT)
            demo.commit(workspace)
            gate(2, "stale or mismatched evidence scope (fingerprint)")

            demo.write_receipt(workspace, "pass", updated)
            gate(0)

            other = root / "unaffected"
            subprocess.run(["git", "clone", "-q", str(workspace), str(other)], check=True)
            demo.write_receipt(other, "fail", updated)
            plan = root / "plan.json"
            plan.write_text(json.dumps({
                "version": 1, "global_paths": [], "systems": {
                    ident: {"workspace": str(location), "policy": str(policy), "decision": "merge",
                            "paths": [ident], "depends_on": []}
                    for ident, location in (("selected", workspace), ("unaffected", other))
                },
            }), encoding="utf-8")
            system_logs = root / "system-logs"
            systems = [sys.executable, str(demo.ROOT / "delivery_assurance.py"), "systems",
                       "--plan", str(plan), "--candidate", demo.CANDIDATE, "--environment", demo.ENVIRONMENT,
                       "--log-dir", str(system_logs), "--trudag", TRUDAG]
            result = subprocess.run([*systems, "--system", "selected"], capture_output=True, text=True)
            self.assertEqual((result.returncode, result.stdout, result.stderr), (0, "", ""))
            run, = system_logs.iterdir()
            self.assertFalse((run / "unaffected").exists())
            result = subprocess.run([*systems, "--all"], capture_output=True, text=True)
            self.assertEqual(result.returncode, 1, result.stderr)
            self.assertIn("unaffected/EVAL-001 contradiction", result.stderr)


if __name__ == "__main__":
    unittest.main()
