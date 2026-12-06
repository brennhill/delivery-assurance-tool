"""A required check must prove it fails when its subject is broken before the gate trusts it."""

import contextlib
import difflib
import io
import json
import unittest
from pathlib import Path

from delivery_assurance.evidence.sensitivity.gateways.fault_workspace import GitPatchWorkspace
from delivery_assurance.evidence.sensitivity.sensitivity_domain import (
    ReceiptScope,
    check_sensitivity,
)
from delivery_assurance.evidence.sensitivity.sensitivity_service import (
    SensitivityRun,
    produce_receipts,
)
from delivery_assurance.evidence.test_run.gateways.pytest_runner import PytestWorkerRunner
from delivery_assurance.evidence.test_run.test_run_service import Runner
from delivery_assurance.gating.policy.policy_domain import (
    Fault,
    Sensitivity,
    fault_digest,
    load_sensitivity,
)
from delivery_assurance.main import main as delivery_assurance_main
from delivery_assurance.platform.documents import GateError
from tests.evidence.test_run import test_pytest_adapter
from tests.evidence.test_run.test_pytest_adapter import IDENT, PYTEST_VERSION
from tests.gating.gate.test_gate import GateCase, receipt, score

NODE = "tests/test_importer.py::test_importer"
FINGERPRINT = "sha256:" + "a" * 64
SOURCE = (
    "import os\n\n\ndef total(rows):\n    return sum(rows) + bool(os.environ.get('APP_FAULT'))\n"
)
TEST = (
    "from pathlib import Path\n\nimport pytest\n\n\n"
    '@pytest.mark.criterion("importer.SC1")\n'
    "def test_importer():\n"
    "    namespace = {}\n"
    '    exec((Path(__file__).parents[1] / "src" / "app.py").read_text(), namespace)\n'
    '    assert namespace["total"]([1, 2]) == 3\n'
)


def main(argv):
    return delivery_assurance_main(["pytest-evidence", *argv])


def patch_for(path, before, after):
    return "".join(
        difflib.unified_diff(
            before.splitlines(keepends=True),
            after.splitlines(keepends=True),
            f"a/{path}",
            f"b/{path}",
        )
    )


@unittest.skipUnless(PYTEST_VERSION, "install the project's dev group")
class ReceiptTests(unittest.TestCase):
    setUp = test_pytest_adapter.PytestEvidenceTests.setUp
    approve_harness = test_pytest_adapter.PytestEvidenceTests.approve_harness

    def write_policy(self, faults, level="required"):
        self.policy = self.root / "policy" / "policy.json"
        self.policy.parent.mkdir(exist_ok=True)
        entry = {"faults": faults} if level is None else {"level": level, "faults": faults}
        self.policy.write_text(
            json.dumps(
                {
                    "version": 1,
                    "decisions": {"merge": {IDENT: FINGERPRINT}},
                    "sensitivity": {IDENT: entry},
                }
            )
        )

    def write_patch(self, name, path, before, after):
        (self.policy.parent / name).write_text(patch_for(path, before, after))
        return {"id": name.removesuffix(".patch"), "patch": name}

    def produce(self, test=NODE):
        return produce_receipts(
            SensitivityRun(
                self.root, self.policy, "merge", IDENT, test, self.artifact, self.receipts, 30
            ),
            Runner.load(self.spec),
            GitPatchWorkspace(),
            PytestWorkerRunner(),
        )

    def scope(self, fingerprint=FINGERPRINT, test=NODE, *, receipts=True):
        directory = self.receipts if receipts else None
        return ReceiptScope(IDENT, fingerprint, test, directory, self.policy.parent, self.root)

    def statuses(self, **scope):
        sensitivity = load_sensitivity(self.policy)[IDENT]
        return check_sensitivity(self.scope(**scope), sensitivity)

    def prepare_application(self):
        (self.root / "src").mkdir()
        (self.root / "src" / "app.py").write_text(SOURCE)
        self.test.write_text(TEST)
        self.approve_harness()
        self.receipts = self.root / "receipts"
        self.write_policy([])

    def test_only_completed_failures_count_as_detection(self):
        self.prepare_application()
        broken = SOURCE.replace("sum(rows)", "sum(rows) - 1")
        cosmetic = SOURCE.replace("import os\n", "import os  # unchanged behavior\n")
        stale = SOURCE.replace("sum(rows)", "max(rows)")
        faults = [
            self.write_patch("off-by-one.patch", "src/app.py", SOURCE, broken),
            {"id": "env-fault", "fixture": {"env": {"APP_FAULT": "1"}}},
            self.write_patch("cosmetic.patch", "src/app.py", SOURCE, cosmetic),
            self.write_patch("stale.patch", "src/app.py", stale, stale + "# x\n"),
            self.write_patch("harness.patch", "tests/test_importer.py", TEST, TEST + "# x\n"),
        ]
        self.write_policy(faults, level=None)
        self.produce()
        statuses = self.statuses()
        self.assertEqual(statuses["off-by-one"], "detected")
        self.assertEqual(statuses["env-fault"], "detected")
        self.assertIn("was undetected: the check passed", statuses["cosmetic"])
        self.assertIn("no longer applies", statuses["stale"])
        self.assertIn("changes the approved test harness", statuses["harness"])
        self.assertEqual((self.root / "src" / "app.py").read_text(), SOURCE)

    def test_receipts_go_stale_with_the_fault_or_fingerprint_and_resist_tampering(self):
        self.prepare_application()
        broken = SOURCE.replace("sum(rows)", "sum(rows) - 1")
        self.write_policy([self.write_patch("off-by-one.patch", "src/app.py", SOURCE, broken)])
        self.produce()
        self.assertEqual(self.statuses(), {"off-by-one": "detected"})
        other = "sha256:" + "b" * 64
        self.assertIn("stale", self.statuses(fingerprint=other)["off-by-one"])
        decoy = self.statuses(test="tests/test_decoy.py::test_decoy")["off-by-one"]
        self.assertIn("not the gated test", decoy)
        self.assertIn("names no test", self.statuses(test=None)["off-by-one"])
        log = self.receipts / IDENT / "off-by-one" / "pytest.log"
        log.write_text(log.read_text() + "edited\n")
        self.assertIn("log does not match", self.statuses()["off-by-one"])
        (self.policy.parent / "off-by-one.patch").write_text(
            patch_for("src/app.py", SOURCE, SOURCE.replace("sum(rows)", "sum(rows) + 1"))
        )
        self.assertIn("stale", self.statuses()["off-by-one"])
        self.assertEqual(
            self.statuses(receipts=False), {"off-by-one": "no sensitivity receipts were supplied"}
        )

    def test_cli_and_refusals(self):
        self.prepare_application()
        self.write_policy([{"id": "env-fault", "fixture": {"env": {"APP_FAULT": "1"}}}])
        command = [
            "sensitivity",
            "--root",
            str(self.root),
            "--runner",
            str(self.spec),
            "--policy",
            str(self.policy),
            "--decision",
            "merge",
            "--evaluation",
            IDENT,
            "--test",
            NODE,
            "--artifact",
            str(self.artifact),
            "--output",
            str(self.receipts),
        ]
        stdout, stderr = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(stdout), contextlib.redirect_stderr(stderr):
            self.assertEqual(main(command), 0, stderr.getvalue())
        self.assertEqual(stdout.getvalue().strip(), str((self.receipts / IDENT).resolve()))
        self.assertEqual(self.statuses(), {"env-fault": "detected"})
        cosmetic = SOURCE.replace("import os\n", "import os  # same behavior\n")
        self.write_policy([self.write_patch("cosmetic.patch", "src/app.py", SOURCE, cosmetic)])
        with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(stderr):
            self.assertEqual(main(command), 1)
        self.assertIn(f"{IDENT}/cosmetic undetected", stderr.getvalue())
        unknown = [("OTHER-EVAL" if part == IDENT else part) for part in command]
        with contextlib.redirect_stderr(stderr):
            self.assertEqual(main(unknown), 2)
        self.assertIn("does not require 'OTHER-EVAL'", stderr.getvalue())
        self.test.write_text(TEST + "# drift\n")
        with self.assertRaisesRegex(GateError, "harness differs"):
            self.produce()

    def test_decoy_tests_and_failing_baselines_are_refused(self):
        self.prepare_application()
        self.write_policy([{"id": "env-fault", "fixture": {"env": {"APP_FAULT": "1"}}}])
        decoy = self.root / "other" / "test_decoy.py"
        decoy.parent.mkdir()
        decoy.write_text("def test_decoy():\n    assert False\n")
        with self.assertRaisesRegex(GateError, "outside the approved harness inputs"):
            self.produce("other/test_decoy.py::test_decoy")
        (self.root / "src" / "app.py").write_text(SOURCE.replace("sum(rows)", "sum(rows) - 1"))
        with self.assertRaisesRegex(GateError, "must pass without a fault first: it failed"):
            self.produce()


class PolicyTests(unittest.TestCase):
    def test_sensitivity_shapes_and_digests(self):
        root = Path(self.id().replace(".", "_"))
        cases = [
            ({"E": {"level": "maybe", "faults": [{"id": "f", "patch": "p"}]}}, "level"),
            ({"E": {"faults": []}}, "fault list"),
            ({"E": {"faults": [{"id": "bad id", "patch": "p"}]}}, "stable id"),
            ({"E": {"faults": [{"id": "f", "fixture": {"env": {}}}]}}, "patch path or a fixture"),
            ({"E": {"faults": [{"id": "f", "patch": "p"}, {"id": "f", "patch": "q"}]}}, "distinct"),
            ([], "must map"),
            ({"OTHER": {"faults": [{"id": "f", "patch": "p"}]}}, "no decision requires"),
        ]
        import tempfile  # noqa: PLC0415

        with tempfile.TemporaryDirectory() as directory:
            policy = Path(directory) / "policy.json"
            for sensitivity, message in cases:
                policy.write_text(
                    json.dumps(
                        {
                            "version": 1,
                            "decisions": {"merge": {"E": FINGERPRINT}},
                            "sensitivity": sensitivity,
                        }
                    )
                )
                with self.subTest(message), self.assertRaisesRegex(GateError, message):
                    load_sensitivity(policy)
            policy.write_text(json.dumps({"version": 1}))
            self.assertEqual(load_sensitivity(policy), {})
            with self.assertRaisesRegex(GateError, "could not read fault patch"):
                fault_digest(Fault("f", patch="missing.patch"), Path(directory))
        env = Fault("f", env=(("A", "1"),))
        self.assertNotEqual(
            fault_digest(env, root), fault_digest(Fault("f", env=(("A", "2"),)), root)
        )
        self.assertTrue(Sensitivity("required", (env,)).required)
        self.assertFalse(Sensitivity("advisory", (env,)).required)


class GateSensitivityTests(GateCase):
    """Required sensitivity gaps block the decision; advisory gaps are only summarized."""

    def gate_with(self, level, receipts=None):
        self.policy.write_text(
            json.dumps(
                {
                    "version": 1,
                    "decisions": {"merge": {"EVAL-001": FINGERPRINT}},
                    "sensitivity": {
                        "EVAL-001": {"level": level, "faults": [{"id": "f1", "patch": "f1.patch"}]}
                    },
                }
            )
        )
        (self.root / "f1.patch").write_text("patch\n")
        flags = () if receipts is None else ("--sensitivity-receipts", str(receipts))
        verification = {"kind": "test", "test": "tests/test_x.py::test_x"}
        result = receipt("EVAL-001", "pass", verification=verification)
        return self.gate([score("EVAL-001", 1)], [result], scope_flags=flags)

    def summary_dir(self):
        return max(self.logs.iterdir(), key=lambda path: path.stat().st_mtime_ns)

    def summary(self):
        return json.loads((self.summary_dir() / "summary.json").read_text())

    def test_required_gap_is_incomplete_and_advisory_gap_is_summarized(self):
        result = self.gate_with("required")
        self.assertEqual(result.returncode, 2)
        self.assertIn(
            "EVAL-001 incomplete - sensitivity: no sensitivity receipts were supplied",
            result.stderr,
        )
        self.assertEqual(self.summary()["evaluations"][0]["result"], "incomplete")
        result = self.gate_with("advisory")
        self.assertEqual((result.returncode, result.stderr), (0, ""))
        self.assertEqual(
            self.summary()["evaluations"][0]["sensitivity"],
            {"f1": "no sensitivity receipts were supplied"},
        )

    def test_detected_receipt_passes(self):
        receipts = self.root / "receipts"
        log = receipts / "EVAL-001" / "f1" / "pytest.log"
        log.parent.mkdir(parents=True)
        log.write_text("1 failed\n")
        (self.root / "f1.patch").write_text("patch\n")
        from delivery_assurance.platform.digests import file_digest  # noqa: PLC0415

        (receipts / "EVAL-001" / "f1.json").write_text(
            json.dumps(
                {
                    "evaluation": "EVAL-001",
                    "fault": "f1",
                    "test": "tests/test_x.py::test_x",
                    "fingerprint": FINGERPRINT,
                    "fault_digest": fault_digest(Fault("f1", patch="f1.patch"), self.root),
                    "outcome": "detected",
                    "log_digest": file_digest(log),
                    "patched_files": {},
                }
            )
        )
        (self.root / "f1.patch").write_text("patch\n")
        (self.root / ".git").mkdir()
        result = self.gate_with("required", receipts)
        self.assertEqual((result.returncode, result.stderr), (0, ""))
        self.assertIn("faults detected 1/1", (self.summary_dir() / "summary.md").read_text())

    def test_invalid_sensitivity_blocks_before_scoring(self):
        self.policy.write_text(
            json.dumps(
                {
                    "version": 1,
                    "decisions": {"merge": {"EVAL-001": FINGERPRINT}},
                    "sensitivity": {"EVAL-001": {"faults": []}},
                }
            )
        )
        result = self.gate()
        self.assertEqual(result.returncode, 2)
        self.assertIn("needs a fault list", result.stderr)
        self.assertFalse(self.logs.exists() and any(self.logs.iterdir()))


if __name__ == "__main__":
    unittest.main()
