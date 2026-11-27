"""Integration checks with the released Eclipse TSF CLI."""

import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest

from examples import demo

TRUDAG = shutil.which(os.environ.get("TRUDAG_TEST_CLI", "trudag"))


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


if __name__ == "__main__":
    unittest.main()
