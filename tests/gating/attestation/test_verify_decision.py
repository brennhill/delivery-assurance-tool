"""verify-decision exits 0 only for a verified statement of a passing decision for the candidate.

Bead dat-prd.8: exit 1 for a verified statement of a failing decision, and exit 2 when the bundle,
signer, statement, candidate or decision cannot be verified.
"""

import contextlib
import io
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from sigstore.errors import VerificationError

from delivery_assurance.evidence.signature.gateways.sigstore import (
    IN_TOTO_PAYLOAD,
    MISSING,
    SigstoreVerifier,
)
from delivery_assurance.gating.attestation.attestation_cli import attestation_cli_main
from delivery_assurance.gating.attestation.attestation_domain import (
    AttestedEvaluation,
    DecisionRecord,
    check_decision_statement,
    decision_statement,
    render_statement,
)
from delivery_assurance.gating.policy.policy_domain import SignerIdentity
from delivery_assurance.main import main
from tests.gating.gate.test_gate import ENVIRONMENT, FINGERPRINT

CANDIDATE = "sha256:" + "c" * 64
IDENTITY = "https://ci.example.invalid/workflows/gate@refs/heads/main"
ISSUER = "https://issuer.example.invalid"


def statement_for(candidate=CANDIDATE, exit_status=0, decision="merge", summary=None):
    record = DecisionRecord(
        decision=decision,
        candidate=candidate,
        exit_status=exit_status,
        tool_version="1.2.3",
        policy_digest=FINGERPRINT,
        environment=ENVIRONMENT,
        evaluations=(AttestedEvaluation("EVAL-001", "pass", FINGERPRINT),),
    )
    return decision_statement(record, summary)


class IdentityVerifier:
    """Accept any bundle signed by the expected identity, as Sigstore would after verifying it."""

    def __init__(self, identity=IDENTITY, issuer=ISSUER):
        self.expected = (identity, issuer)

    def verify_statement(self, _statement, bundle, signer):
        if not bundle.is_file():
            return f"could not read {bundle.name}"
        if (signer.identity, signer.issuer) != self.expected:
            return "signature verification failed: certificate identity does not match"
        return None


class CheckTests(unittest.TestCase):
    def test_exit_status_maps_to_verdict(self):
        cases = [(0, 0), (1, 1), (2, 1)]
        for exit_status, status in cases:
            with self.subTest(exit_status=exit_status):
                verdict = check_decision_statement(
                    statement_for(exit_status=exit_status), CANDIDATE, "merge"
                )
                self.assertEqual(verdict.status, status, verdict.message)
        for exit_status in (3, -1, "0", True, None, 0.0):
            with self.subTest(exit_status=exit_status):
                verdict = check_decision_statement(
                    statement_for(exit_status=exit_status), CANDIDATE, None
                )
                self.assertEqual(verdict.status, 2)
                self.assertIn("exit_status", verdict.message)

    def test_outcome_statement_requires_exact_environment_policy_and_evidence_digest(self):
        record = DecisionRecord(
            "merge",
            CANDIDATE,
            0,
            "test-version",
            FINGERPRINT,
            ENVIRONMENT,
            (AttestedEvaluation("OUTEVAL-ORDER", "pass", FINGERPRINT, CANDIDATE),),
        )
        statement = decision_statement(record, None)
        self.assertEqual(check_decision_statement(statement, CANDIDATE, "merge").status, 2)
        self.assertEqual(
            check_decision_statement(
                statement, CANDIDATE, "merge", environment="other", policy_digest=FINGERPRINT
            ).status,
            2,
        )
        self.assertEqual(
            check_decision_statement(
                statement, CANDIDATE, "merge", environment=ENVIRONMENT, policy_digest=CANDIDATE
            ).status,
            2,
        )
        self.assertEqual(
            check_decision_statement(
                statement, CANDIDATE, "merge", environment=ENVIRONMENT, policy_digest=FINGERPRINT
            ).status,
            0,
        )
        statement["predicate"]["evaluations"][0].pop("evidence_digest")
        self.assertEqual(
            check_decision_statement(
                statement, CANDIDATE, "merge", environment=ENVIRONMENT, policy_digest=FINGERPRINT
            ).status,
            2,
        )
        statement["predicate"]["exit_status"] = 2
        self.assertEqual(
            check_decision_statement(
                statement, CANDIDATE, "merge", environment=ENVIRONMENT, policy_digest=FINGERPRINT
            ).status,
            2,
        )

    def test_statement_shape_subject_candidate_and_decision(self):
        valid = statement_for()
        wrong_type = {**valid, "_type": "https://in-toto.io/Statement/v0.1"}
        wrong_predicate = {**valid, "predicateType": "https://slsa.dev/provenance/v1"}
        no_subject = {**valid, "subject": []}
        other_subject = {
            **valid,
            "subject": [{"name": "candidate", "digest": {"sha256": "d" * 64}}],
        }
        relabeled = {
            **valid,
            "predicate": {**valid["predicate"], "candidate": "sha256:" + "d" * 64},
        }
        cases = [
            ([], "is not a"),
            (wrong_type, "is not a"),
            (wrong_predicate, "is not a"),
            ({**valid, "predicate": []}, "is not a"),
            (no_subject, "names no subject"),
            (other_subject, "subject is not candidate"),
            (relabeled, "attests candidate"),
        ]
        for statement, message in cases:
            with self.subTest(message):
                verdict = check_decision_statement(statement, CANDIDATE, None)
                self.assertEqual(verdict.status, 2)
                self.assertIn(message, verdict.message)
        verdict = check_decision_statement(valid, CANDIDATE, "release")
        self.assertEqual(verdict.status, 2)
        self.assertIn("attests decision 'merge', not 'release'", verdict.message)
        self.assertEqual(check_decision_statement(valid, CANDIDATE, None).status, 0)

    def test_non_digest_candidate_is_bound_by_the_predicate(self):
        statement = statement_for(candidate="build-421", summary="d" * 64)
        self.assertEqual(check_decision_statement(statement, "build-421", "merge").status, 0)
        self.assertEqual(check_decision_statement(statement, "build-422", "merge").status, 2)


class CliTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.statement = self.root / "decision.intoto.json"
        self.bundle = self.root / "decision.intoto.json.sigstore.json"
        self.statement.write_text(render_statement(statement_for()))
        self.bundle.write_text("{}")

    def run_tool(self, verifier, *extra, candidate=CANDIDATE, identity=IDENTITY):
        argv = [
            "--statement",
            str(self.statement),
            "--bundle",
            str(self.bundle),
            "--identity",
            identity,
            "--issuer",
            ISSUER,
            "--candidate",
            candidate,
            *extra,
        ]
        stderr = io.StringIO()
        with (
            contextlib.redirect_stderr(stderr),
            patch(
                "delivery_assurance.gating.attestation.attestation_cli.statement_verifier",
                return_value=verifier,
            ),
        ):
            status = attestation_cli_main(argv)
        return status, stderr.getvalue()

    def test_verified_pass(self):
        self.assertEqual(self.run_tool(IdentityVerifier(), "--decision", "merge"), (0, ""))

    def test_verified_failing_decision(self):
        self.statement.write_text(render_statement(statement_for(exit_status=1)))
        status, stderr = self.run_tool(IdentityVerifier())
        self.assertEqual(status, 1)
        self.assertIn("@decision contradiction - the signed decision did not pass", stderr)

    def test_wrong_candidate_or_decision(self):
        status, stderr = self.run_tool(IdentityVerifier(), candidate="sha256:" + "d" * 64)
        self.assertEqual(status, 2)
        self.assertIn("@decision incomplete - the statement's subject is not candidate", stderr)
        status, stderr = self.run_tool(IdentityVerifier(), "--decision", "release")
        self.assertEqual(status, 2)
        self.assertIn("attests decision", stderr)

    def test_wrong_identity_or_missing_bundle(self):
        status, stderr = self.run_tool(IdentityVerifier(), identity="https://attacker.invalid")
        self.assertEqual(status, 2)
        self.assertIn("certificate identity does not match", stderr)
        self.bundle.unlink()
        self.assertEqual(self.run_tool(IdentityVerifier())[0], 2)

    def test_unreadable_statement_after_verification(self):
        self.statement.write_text("{not json")
        status, stderr = self.run_tool(IdentityVerifier())
        self.assertEqual(status, 2)
        self.assertIn("invalid JSON in decision statement", stderr)

    def test_tampered_statement_does_not_match_the_signed_payload(self):
        signed = self.statement.read_bytes()
        self.statement.write_text(render_statement(statement_for(exit_status=0, decision="other")))
        verifier = SigstoreVerifier(
            verifier_factory=lambda **_: SimpleNamespace(
                verify_dsse=lambda _bundle, _policy: (IN_TOTO_PAYLOAD, signed)
            )
        )
        with patch("sigstore.models.Bundle.from_json", return_value=SimpleNamespace()):
            status, stderr = self.run_tool(verifier)
        self.assertEqual(status, 2)
        self.assertIn("the signed statement differs from the statement file", stderr)

    def test_usage_errors_are_incomplete(self):
        stderr = io.StringIO()
        with contextlib.redirect_stderr(stderr), self.assertRaises(SystemExit) as raised:
            attestation_cli_main(["--statement", str(self.statement)])
        self.assertEqual(raised.exception.code, 2)

    def test_registered_as_a_command(self):
        stderr = io.StringIO()
        with contextlib.redirect_stderr(stderr):
            status = main(
                [
                    "verify-decision",
                    "--statement",
                    str(self.statement),
                    "--bundle",
                    str(self.root / "missing.json"),
                    "--identity",
                    IDENTITY,
                    "--issuer",
                    ISSUER,
                    "--candidate",
                    CANDIDATE,
                ]
            )
        self.assertEqual(status, 2)
        self.assertIn("@decision incomplete - ", stderr.getvalue())


class FakeDsse:
    def __init__(self, result=None, error=None):
        self.result, self.error = result, error
        self.policies = []

    def verify_dsse(self, _bundle, policy):
        self.policies.append(policy)
        if self.error is not None:
            raise self.error
        return self.result


class StatementGatewayTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        root = Path(temporary.name)
        self.statement = root / "decision.intoto.json"
        self.statement.write_text(render_statement(statement_for()))
        self.bundle = root / "bundle.json"
        self.bundle.write_text("{}")
        self.signer = SignerIdentity(IDENTITY, ISSUER)

    def verify(self, fake):
        verifier = SigstoreVerifier(verifier_factory=lambda **_: fake)
        with patch("sigstore.models.Bundle.from_json", return_value=SimpleNamespace()):
            return verifier.verify_statement(self.statement, self.bundle, self.signer)

    def test_exact_payload_from_the_expected_identity(self):
        fake = FakeDsse((IN_TOTO_PAYLOAD, self.statement.read_bytes()))
        self.assertIsNone(self.verify(fake))
        (policy,) = fake.policies
        self.assertEqual(policy._identity, IDENTITY)  # noqa: SLF001
        self.assertIn("is not an in-toto statement", self.verify(FakeDsse(("text/plain", b""))))
        failed = self.verify(FakeDsse(error=VerificationError("identity mismatch")))
        self.assertEqual(failed, "signature verification failed: identity mismatch")

    def test_missing_extra(self):
        verifier = SigstoreVerifier(verifier_factory=lambda **_: self.fail("no network"))
        with patch.dict(sys.modules, {"sigstore.models": None}):
            self.assertEqual(
                verifier.verify_statement(self.statement, self.bundle, self.signer), MISSING
            )


if __name__ == "__main__":
    unittest.main()
