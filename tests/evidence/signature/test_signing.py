"""When a policy requires signing, each passing evidence record needs a bundle from the signer."""

import hashlib
import json
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from sigstore.errors import VerificationError

from delivery_assurance.evidence.signature.gateways import sigstore as adapter
from delivery_assurance.evidence.signature.gateways.sigstore import (
    IN_TOTO_PAYLOAD,
    MISSING,
    SigstoreVerifier,
)
from delivery_assurance.evidence.signature.signature_domain import signature_problem
from delivery_assurance.gating.gate.gate_service import TrustChecks
from delivery_assurance.gating.policy.policy_domain import (
    Fault,
    Sensitivity,
    SignerIdentity,
    fault_digest,
    load_signing,
)
from delivery_assurance.platform.digests import file_digest
from delivery_assurance.platform.documents import GateError
from tests.gating.gate.test_gate import FINGERPRINT, GateCase, receipt, score

SIGNER = SignerIdentity("ci@example.invalid", "https://issuer.example.invalid")


class Recorder:
    def __init__(self, problem=None):
        self.problem = problem
        self.calls = []

    def verify(self, evidence, bundle, signer):
        self.calls.append((evidence.name, bundle.name, signer))
        return self.problem


class CoreTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.record = self.root / "EVAL-001.json"
        self.record.write_text("{}")

    def test_signature_problem_paths(self):
        recorder = Recorder()
        self.assertIn("no attestation verifier", signature_problem(str(self.record), SIGNER, None))
        self.assertIn("requires an evidence record", signature_problem(None, SIGNER, recorder))
        self.assertIn("is not a file", signature_problem("artifact://x", SIGNER, recorder))
        self.assertIn("is unsigned", signature_problem(str(self.record), SIGNER, recorder))
        (self.root / "EVAL-001.json.sigstore.json").write_text("{}")
        self.assertIsNone(signature_problem(str(self.record), SIGNER, recorder))
        self.assertEqual(recorder.calls, [("EVAL-001.json", "EVAL-001.json.sigstore.json", SIGNER)])
        self.assertEqual(
            signature_problem(str(self.record), SIGNER, Recorder("mismatch")), "mismatch"
        )

    def test_signed_record_must_match_the_result(self):
        result = {
            "id": "EVAL-001",
            "candidate": "c",
            "fingerprint": FINGERPRINT,
            "environment": "e",
            "outcome": "pass",
        }
        self.record.write_text(json.dumps(result))
        (self.root / "EVAL-001.json.sigstore.json").write_text("{}")
        self.assertIsNone(signature_problem(str(self.record), SIGNER, Recorder(), result))
        other = {**result, "outcome": "fail", "candidate": "x"}
        self.assertIn(
            "disagrees with the result on candidate, outcome",
            signature_problem(str(self.record), SIGNER, Recorder(), other),
        )
        self.record.write_text("[]")
        self.assertIn(
            "not a JSON object", signature_problem(str(self.record), SIGNER, Recorder(), result)
        )

    def test_sensitivity_receipts_need_signatures(self):
        receipts = self.root / "receipts"
        (receipts / "EVAL-001" / "f1").mkdir(parents=True)
        log = receipts / "EVAL-001" / "f1" / "pytest.log"
        log.write_text("1 failed\n")
        (self.root / "app.py").write_text("x = 1\n")
        (self.root / "f1.patch").write_text(
            "--- a/app.py\n+++ b/app.py\n@@ -1 +1 @@\n-x = 1\n+x = 2\n"
        )
        fault = Fault("f1", patch="f1.patch")
        (receipts / "EVAL-001" / "f1.json").write_text(
            json.dumps(
                {
                    "evaluation": "EVAL-001",
                    "test": "t::t",
                    "fingerprint": FINGERPRINT,
                    "fault_digest": fault_digest(fault, self.root),
                    "outcome": "detected",
                    "log_digest": file_digest(log),
                    "patched_files": {"app.py": file_digest(self.root / "app.py")},
                }
            )
        )
        trust = TrustChecks(
            {"EVAL-001": Sensitivity("required", (fault,))},
            SIGNER,
            Recorder(),
            receipts,
            self.root,
            source_root=self.root,
        )
        result = {"verification": {"kind": "test", "test": "t::t"}}
        gaps, faults = trust.gaps("EVAL-001", FINGERPRINT, result, None, passed=False)
        self.assertIn("receipt signature", faults["f1"])
        self.assertEqual(len(gaps), 1)
        (receipts / "EVAL-001" / "f1.json.sigstore.json").write_text("{}")
        gaps, faults = trust.gaps("EVAL-001", FINGERPRINT, result, None, passed=False)
        self.assertEqual((gaps, faults), ([], {"f1": "detected"}))

    def test_policy_signing_shape(self):
        policy = self.root / "policy.json"
        policy.write_text(json.dumps({"version": 1}))
        self.assertIsNone(load_signing(policy))
        policy.write_text(json.dumps({"version": 1, "signing": {"identity": "i", "issuer": "s"}}))
        self.assertEqual(load_signing(policy), SignerIdentity("i", "s"))
        policy.write_text(json.dumps({"version": 1, "signing": {"identity": " ", "issuer": "s"}}))
        with self.assertRaisesRegex(GateError, "nonblank identity and issuer"):
            load_signing(policy)


class FakeVerifier:
    def __init__(self, dsse=None, error=None):
        self.dsse = dsse
        self.error = error
        self.calls = []

    def verify_artifact(self, content, _bundle, policy):
        self.calls.append(("artifact", content, policy))
        if self.error:
            raise self.error

    def verify_dsse(self, _bundle, policy):
        self.calls.append(("dsse", policy))
        if self.error:
            raise self.error
        return self.dsse


class AdapterTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.record = self.root / "EVAL-001.json"
        self.record.write_bytes(b'{"id": "EVAL-001"}')
        self.bundle = self.root / "EVAL-001.json.sigstore.json"
        self.digest = hashlib.sha256(self.record.read_bytes()).hexdigest()

    def verify(self, fake, document):
        self.bundle.write_text(json.dumps(document))
        verifier = SigstoreVerifier(verifier_factory=lambda **_: fake)
        with patch("sigstore.models.Bundle.from_json", return_value=SimpleNamespace()):
            return verifier.verify(self.record, self.bundle, SIGNER)

    def statement(self, digest=None, kind="https://in-toto.io/Statement/v1"):
        subject = [{"name": "EVAL-001.json", "digest": {"sha256": digest or self.digest}}]
        return json.dumps({"_type": kind, "subject": subject}).encode()

    def test_message_signature_is_verified_against_the_record_and_identity(self):
        fake = FakeVerifier()
        self.assertIsNone(self.verify(fake, {"messageSignature": {}}))
        ((kind, content, policy),) = fake.calls
        self.assertEqual((kind, content), ("artifact", self.record.read_bytes()))
        self.assertEqual(policy._identity, SIGNER.identity)  # noqa: SLF001
        failing = FakeVerifier(error=VerificationError("wrong identity"))
        self.assertEqual(
            self.verify(failing, {"messageSignature": {}}),
            "signature verification failed: wrong identity",
        )

    def test_in_toto_attestation_must_name_the_record(self):
        dsse = {"dsseEnvelope": {}}
        self.assertIsNone(self.verify(FakeVerifier((IN_TOTO_PAYLOAD, self.statement())), dsse))
        cases = [
            ((IN_TOTO_PAYLOAD, self.statement("0" * 64)), "does not name this evidence record"),
            (("text/plain", self.statement()), "is not an in-toto statement"),
            ((IN_TOTO_PAYLOAD, b"not json"), "is not JSON"),
            ((IN_TOTO_PAYLOAD, self.statement(kind="other")), "is not an in-toto statement"),
        ]
        for result, message in cases:
            with self.subTest(message):
                self.assertIn(message, self.verify(FakeVerifier(result), dsse))

    def test_unusable_bundles_and_missing_extra(self):
        self.bundle.write_text("{}")
        never = SigstoreVerifier(verifier_factory=lambda **_: self.fail("no network"))
        self.assertIn(
            "signature verification failed", never.verify(self.record, self.bundle, SIGNER)
        )
        self.bundle.write_bytes(b" " * (adapter.BUNDLE_LIMIT_BYTES + 1))
        self.assertIn("exceeds", never.verify(self.record, self.bundle, SIGNER))
        with patch.dict(sys.modules, {"sigstore.errors": None}):
            self.assertEqual(never.verify(self.record, self.bundle, SIGNER), MISSING)


class GateSigningTests(GateCase):
    def signed_policy(self):
        self.policy.write_text(
            json.dumps(
                {
                    "version": 1,
                    "decisions": {"merge": {"EVAL-001": FINGERPRINT}},
                    "signing": {"identity": SIGNER.identity, "issuer": SIGNER.issuer},
                }
            )
        )

    def test_unsigned_or_unverifiable_evidence_is_incomplete(self):
        self.signed_policy()
        record = self.root / "EVAL-001.json"
        record.write_text("{}")
        result = self.gate(
            [score("EVAL-001", 1)], [receipt("EVAL-001", "pass", evidence=str(record))]
        )
        self.assertEqual(result.returncode, 2)
        self.assertIn("EVAL-001 incomplete - signature: evidence record", result.stderr)
        self.assertIn("is unsigned", result.stderr)
        (self.root / "EVAL-001.json.sigstore.json").write_text("{}")
        result = self.gate(
            [score("EVAL-001", 1)], [receipt("EVAL-001", "pass", evidence=str(record))]
        )
        self.assertEqual(result.returncode, 2)
        self.assertIn("signature verification failed", result.stderr)

    def test_contradictions_are_reported_without_a_signature(self):
        self.signed_policy()
        result = self.gate([score("EVAL-001", 0)], [receipt("EVAL-001", "fail")])
        self.assertEqual(result.returncode, 1)
        self.assertNotIn("signature", result.stderr)


if __name__ == "__main__":
    unittest.main()
