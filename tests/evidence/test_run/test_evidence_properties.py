"""Check that receipts cannot outlive changes to their approved evidence scope."""

import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from hypothesis import given, settings
from hypothesis import strategies as st

from delivery_assurance.evidence.test_run.gateways.pytest_worker import toolchain_digest
from delivery_assurance.evidence.test_run.test_run_service import harness_digest
from delivery_assurance.gating.gate.gate_service import check_evaluation
from delivery_assurance.platform.documents import GateError

DIGEST = "sha256:" + "a" * 64
FIELDS = ("candidate", "fingerprint", "environment", "artifact", "runner_digest")


class EvidenceProperties(unittest.TestCase):
    @given(st.binary(min_size=1, max_size=32))
    def test_changing_one_approved_input_invalidates_evidence(self, suffix):
        scope = dict.fromkeys(FIELDS, DIGEST)
        result = {**scope, "outcome": "pass", "evidence": "receipt.json"}
        scores = [{"origin": "Validator", "score": 1}]
        self.assertEqual(check_evaluation(scores, [result], scope)[0], 0)
        for field in FIELDS:
            changed = {**scope, field: scope[field] + suffix.hex()}
            self.assertEqual(check_evaluation(scores, [result], changed)[0], 2, field)

    @given(st.binary(max_size=64), st.binary(min_size=1, max_size=16))
    @settings(max_examples=30)
    def test_harness_snapshot_includes_fixture_and_helper_bytes(self, content, change):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            tests = root / "tests"
            tests.mkdir()
            fixture = tests / "conftest.py"
            fixture.write_bytes(content)
            helper = tests / "helper.py"
            helper.write_bytes(content)
            original = harness_digest(root, ("tests",))
            fixture.write_bytes(content + change)
            self.assertNotEqual(harness_digest(root, ("tests",)), original)
            fixture.write_bytes(content)
            self.assertEqual(harness_digest(root, ("tests",)), original)
            helper.write_bytes(content + change)
            self.assertNotEqual(harness_digest(root, ("tests",)), original)

    @given(st.binary(max_size=64), st.binary(min_size=1, max_size=16))
    @settings(max_examples=30)
    def test_same_version_toolchain_code_replacement_changes_digest(self, original, change):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            module = root / "pytest.py"
            module.write_bytes(original)
            package = SimpleNamespace(
                metadata={"Name": "pytest", "Version": "9.2.0"},
                files=[Path("pytest.py")],
                locate_file=lambda name: root / name,
            )
            with patch(
                "delivery_assurance.evidence.test_run.gateways.pytest_worker.distributions",
                return_value=[package],
            ):
                expected = toolchain_digest()
                module.write_bytes(original + change)
                self.assertNotEqual(toolchain_digest(), expected)

    def test_harness_rejects_directory_symlinks(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            (root / "tests").mkdir()
            (root / "shared").mkdir()
            (root / "tests" / "helpers").symlink_to(root / "shared", target_is_directory=True)
            with self.assertRaisesRegex(GateError, "directory symlink"):
                harness_digest(root, ("tests",))

    def test_operator_pins_require_bound_receipts(self):
        scope = dict.fromkeys(FIELDS, DIGEST)
        result = {**scope, "outcome": "pass", "evidence": "receipt.json"}
        scores = [{"origin": "Validator", "score": 1}]
        legacy = {
            key: value for key, value in result.items() if key not in {"runner_digest", "artifact"}
        }
        self.assertEqual(check_evaluation(scores, [legacy], scope)[0], 2)
        unbound = {k: v for k, v in scope.items() if k not in {"runner_digest", "artifact"}}
        self.assertEqual(check_evaluation(scores, [legacy], unbound)[0], 0)
        unpinned = {key: value for key, value in scope.items() if key != "runner_digest"}
        self.assertEqual(check_evaluation(scores, [result], unpinned)[0], 2)
