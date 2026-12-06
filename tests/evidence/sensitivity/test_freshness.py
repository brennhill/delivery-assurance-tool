"""A patch fault's receipt goes stale when a file the patch modifies changes (dat-prd.9)."""

import json
import unittest

from delivery_assurance.evidence.sensitivity.sensitivity_domain import (
    ReceiptScope,
    check_sensitivity,
    patched_paths,
)
from delivery_assurance.gating.policy.policy_domain import Fault, fault_digest, load_sensitivity
from delivery_assurance.platform.digests import file_digest
from delivery_assurance.platform.documents import GateError
from tests.evidence.sensitivity.test_sensitivity import (
    FINGERPRINT,
    IDENT,
    SOURCE,
    ReceiptTests,
    patch_for,
)
from tests.evidence.test_run.test_pytest_adapter import PYTEST_VERSION
from tests.gating.gate.test_gate import GateCase, receipt, score

ENV_FAULT = {"id": "env-fault", "fixture": {"env": {"APP_FAULT": "1"}}}
STALE = "fault off-by-one patched file src/app.py changed since the receipt, rerun sensitivity"


class PatchedPathTests(unittest.TestCase):
    def test_modified_deleted_renamed_and_created_files(self):
        modified = patch_for("src/app.py", "a = 1\n", "a = 2\n")
        self.assertEqual(patched_paths(modified), ("src/app.py",))
        deleted = "--- a/src/old.py\n+++ /dev/null\n@@ -1 +0,0 @@\n-a = 1\n"
        created = "--- /dev/null\n+++ b/src/new.py\n@@ -0,0 +1 @@\n+a = 1\n"
        renamed = "--- a/src/x.py\t2026-01-01\n+++ b/src/y.py\t2026-01-02\n@@ -1 +1 @@\n-a\n+b\n"
        self.assertEqual(
            patched_paths(deleted + created + renamed), ("src/old.py", "src/x.py", "src/y.py")
        )
        self.assertEqual(patched_paths("patch\n"), ())

    def test_hunk_lines_are_never_read_as_headers(self):
        body = "--- a/src/app.py\n+++ b/src/app.py\n@@ -1,2 +1,2 @@\n--- a/src/decoy.py\n+++ b/x\n"
        self.assertEqual(patched_paths(body), ("src/app.py",))

    def test_unsafe_paths_are_refused(self):
        for header in ("/etc/passwd", "a/../etc/passwd", '"a/src/odd name.py"', "a/src//x.py", "x"):
            with self.subTest(header), self.assertRaisesRegex(GateError, "unsupported path"):
                patched_paths(f"--- {header}\n+++ b/src/app.py\n@@ -1 +1 @@\n-a\n+b\n")


@unittest.skipUnless(PYTEST_VERSION, "install the project's dev group")
class FreshnessReceiptTests(unittest.TestCase):
    setUp = ReceiptTests.setUp
    approve_harness = ReceiptTests.approve_harness
    write_policy = ReceiptTests.write_policy
    write_patch = ReceiptTests.write_patch
    produce = ReceiptTests.produce
    scope = ReceiptTests.scope
    statuses = ReceiptTests.statuses
    prepare_application = ReceiptTests.prepare_application

    def prepare_faults(self):
        self.prepare_application()
        broken = SOURCE.replace("sum(rows)", "sum(rows) - 1")
        patch = self.write_patch("off-by-one.patch", "src/app.py", SOURCE, broken)
        self.write_policy([patch, ENV_FAULT])
        self.produce()
        self.receipt = self.receipts / IDENT / "off-by-one.json"

    def test_editing_or_removing_a_patched_file_makes_the_receipt_stale(self):
        self.prepare_faults()
        recorded = json.loads(self.receipt.read_text())
        digest = file_digest(self.root / "src" / "app.py")
        self.assertEqual(recorded["patched_files"], {"src/app.py": digest})
        env_receipt = json.loads((self.receipts / IDENT / "env-fault.json").read_text())
        self.assertNotIn("patched_files", env_receipt)
        self.assertEqual(self.statuses(), {"off-by-one": "detected", "env-fault": "detected"})
        (self.root / "src" / "app.py").write_text(SOURCE + "# edited\n")
        self.assertEqual(self.statuses(), {"off-by-one": STALE, "env-fault": "detected"})
        (self.root / "src" / "app.py").unlink()
        self.assertEqual(
            self.statuses()["off-by-one"],
            "fault off-by-one patched file src/app.py is missing, rerun sensitivity",
        )

    def test_receipts_without_matching_patched_files_or_checkout_fail_closed(self):
        self.prepare_faults()
        recorded = json.loads(self.receipt.read_text())
        for patched in (
            None,
            {},
            {"src/app.py": recorded["patched_files"]["src/app.py"], "x": "y"},
        ):
            changed = {key: value for key, value in recorded.items() if key != "patched_files"}
            if patched is not None:
                changed["patched_files"] = patched
            self.receipt.write_text(json.dumps(changed))
            with self.subTest(patched=patched):
                self.assertIn("does not record the patched files", self.statuses()["off-by-one"])
        self.receipt.write_text(json.dumps(recorded))
        no_checkout = ReceiptScope(
            IDENT, FINGERPRINT, recorded["test"], self.receipts, self.policy.parent
        )
        statuses = check_sensitivity(no_checkout, load_sensitivity(self.policy)[IDENT])
        self.assertIn("pass --source-root", statuses["off-by-one"])
        self.assertEqual(statuses["env-fault"], "detected")

    def test_patch_with_an_escaping_path_is_incomplete(self):
        self.prepare_application()
        escaping = patch_for("src/app.py", SOURCE, SOURCE + "# x\n").replace(
            "a/src/app.py", "a/../app.py"
        )
        (self.policy.parent / "escape.patch").write_text(escaping)
        self.write_policy([{"id": "escape", "patch": "escape.patch"}])
        _, outcomes = self.produce()
        self.assertEqual(outcomes["escape"].outcome, "incomplete")
        self.assertIn("unsupported path 'a/../app.py'", outcomes["escape"].detail)
        self.assertIn("unsupported path", self.statuses()["escape"])


class GateFreshnessTests(GateCase):
    """The gate checks patched files in the policy's Git checkout, or in ``--source-root``."""

    def setUp(self):
        super().setUp()
        self.source = self.root / "src" / "app.py"
        self.source.parent.mkdir()
        self.source.write_text(SOURCE)
        patch = self.root / "f1.patch"
        patch.write_text(patch_for("src/app.py", SOURCE, SOURCE.replace("sum", "max")))
        self.policy.write_text(
            json.dumps(
                {
                    "version": 1,
                    "decisions": {"merge": {"EVAL-001": FINGERPRINT}},
                    "sensitivity": {"EVAL-001": {"faults": [{"id": "f1", "patch": "f1.patch"}]}},
                }
            )
        )
        self.receipts = self.root / "receipts"
        log = self.receipts / "EVAL-001" / "f1" / "pytest.log"
        log.parent.mkdir(parents=True)
        log.write_text("1 failed\n")
        (self.receipts / "EVAL-001" / "f1.json").write_text(
            json.dumps(
                {
                    "evaluation": "EVAL-001",
                    "fault": "f1",
                    "test": "tests/test_x.py::test_x",
                    "fingerprint": FINGERPRINT,
                    "fault_digest": fault_digest(Fault("f1", patch="f1.patch"), self.root),
                    "outcome": "detected",
                    "log_digest": file_digest(log),
                    "patched_files": {"src/app.py": file_digest(self.source)},
                }
            )
        )

    def run_gate(self, *flags):
        verification = {"kind": "test", "test": "tests/test_x.py::test_x"}
        result = receipt("EVAL-001", "pass", verification=verification)
        receipt_flags = ("--sensitivity-receipts", str(self.receipts), *flags)
        return self.gate([score("EVAL-001", 1)], [result], scope_flags=receipt_flags)

    def test_source_checkout_defaults_to_the_policy_git_root(self):
        result = self.run_gate()
        self.assertEqual(result.returncode, 2)
        self.assertIn(
            "no source checkout to compare patched files with, pass --source-root", result.stderr
        )
        (self.root / ".git").write_text("gitdir: elsewhere\n")
        self.assertEqual(self.run_gate().returncode, 0)
        self.source.write_text(SOURCE + "# edited\n")
        result = self.run_gate()
        self.assertEqual(result.returncode, 2)
        self.assertIn(
            f"EVAL-001 incomplete - sensitivity: {STALE.replace('off-by-one', 'f1')}", result.stderr
        )

    def test_source_root_flag_overrides_the_default(self):
        self.assertEqual(self.run_gate("--source-root", str(self.root)).returncode, 0)
        (self.root / ".git").mkdir()
        other = self.root / "other"
        (other / "src").mkdir(parents=True)
        (other / "src" / "app.py").write_text(SOURCE + "# other\n")
        result = self.run_gate("--source-root", str(other))
        self.assertEqual(result.returncode, 2)
        self.assertIn("patched file src/app.py changed since the receipt", result.stderr)


if __name__ == "__main__":
    unittest.main()
