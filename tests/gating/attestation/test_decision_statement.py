"""Each gate and systems run writes a deterministic in-toto decision statement and can sign it.

Bead dat-prd.8: the statement's subject is the candidate digest (or the summary), its predicate
records the decision, and ``--sign-decision`` fails closed when the decision cannot be signed.
"""

import hashlib
import json
import os
import sys
import tempfile
import unittest
from contextlib import contextmanager
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from delivery_assurance.evidence.signature.gateways.sigstore_signer import (
    MISSING_SIGNER,
    NO_CREDENTIAL,
    SigstoreSigner,
)
from delivery_assurance.evidence.signature.signature_domain import SignatureUnavailableError
from delivery_assurance.gating.attestation.attestation_domain import (
    PREDICATE_TYPE,
    STATEMENT_TYPE,
    AttestedEvaluation,
    DecisionRecord,
    candidate_sha256,
    decision_statement,
)
from delivery_assurance.gating.attestation.attestation_service import (
    STATEMENT_FILE,
    publish_decision,
)
from delivery_assurance.gating.gate.gate_service import GateRequest, verify_gate
from delivery_assurance.platform.documents import GateError
from tests.gating.gate.test_gate import ENVIRONMENT, FINGERPRINT, GateCase, receipt, score
from tests.gating.system.test_systems import SystemsCase

DIGEST = "sha256:" + "c" * 64
BUNDLE = STATEMENT_FILE + ".sigstore.json"


def record(candidate=DIGEST, exit_status=0, evaluations=None, policies=None):
    return DecisionRecord(
        decision="merge",
        candidate=candidate,
        exit_status=exit_status,
        tool_version="1.2.3",
        policy_digest=FINGERPRINT,
        environment=ENVIRONMENT,
        evaluations=evaluations
        if evaluations is not None
        else (
            AttestedEvaluation("EVAL-002", "contradiction", FINGERPRINT),
            AttestedEvaluation("EVAL-001", "pass", FINGERPRINT),
        ),
        policies=policies,
    )


class FakeSigner:
    def __init__(self, error=None):
        self.error = error
        self.signed = []

    def sign_statement(self, statement):
        self.signed.append(statement)
        if self.error is not None:
            raise self.error
        return '{"dsseEnvelope": {}}'


class StatementTests(unittest.TestCase):
    def test_digest_candidate_is_the_subject_and_predicate_is_complete(self):
        statement = decision_statement(record(exit_status=1), None)
        self.assertEqual(statement["_type"], STATEMENT_TYPE)
        self.assertEqual(statement["predicateType"], PREDICATE_TYPE)
        self.assertEqual(
            statement["subject"], [{"name": "candidate", "digest": {"sha256": "c" * 64}}]
        )
        self.assertEqual(
            statement["predicate"],
            {
                "decision": "merge",
                "candidate": DIGEST,
                "exit_status": 1,
                "tool_version": "1.2.3",
                "policy_digest": FINGERPRINT,
                "environment": ENVIRONMENT,
                "evaluations": [
                    {"id": "EVAL-001", "status": "pass", "fingerprint": FINGERPRINT},
                    {"id": "EVAL-002", "status": "contradiction", "fingerprint": FINGERPRINT},
                ],
            },
        )
        self.assertNotIn("policies", statement["predicate"])

    def test_other_candidates_use_the_summary_as_subject(self):
        statement = decision_statement(record(candidate="build-421"), "d" * 64)
        self.assertEqual(
            statement["subject"], [{"name": "summary.json", "digest": {"sha256": "d" * 64}}]
        )
        with self.assertRaisesRegex(ValueError, "summary digest"):
            decision_statement(record(candidate="build-421"), None)

    def test_candidate_digest_boundaries(self):
        self.assertEqual(candidate_sha256(DIGEST), "c" * 64)
        for candidate in (
            "sha256:" + "c" * 63,
            "sha256:" + "C" * 64,
            "sha512:" + "c" * 64,
            "c" * 64,
        ):
            with self.subTest(candidate):
                self.assertIsNone(candidate_sha256(candidate))

    def test_systems_policies_and_empty_evaluations(self):
        statement = decision_statement(
            record(evaluations=(), policies={"b": None, "a": FINGERPRINT}), None
        )
        self.assertEqual(statement["predicate"]["evaluations"], [])
        self.assertEqual(list(statement["predicate"]["policies"]), ["a", "b"])


class PublishTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.run_dir = Path(temporary.name)

    def test_statement_is_deterministic_and_signed_byte_for_byte(self):
        signer = FakeSigner()
        self.assertIsNone(publish_decision(self.run_dir, record(), signer))
        first = (self.run_dir / STATEMENT_FILE).read_bytes()
        self.assertIsNone(publish_decision(self.run_dir, record()))
        self.assertEqual((self.run_dir / STATEMENT_FILE).read_bytes(), first)
        self.assertEqual(signer.signed, [first])
        self.assertEqual((self.run_dir / BUNDLE).read_text(), '{"dsseEnvelope": {}}')
        self.assertNotIn(b"time", first)

    def test_summary_subject_digest(self):
        (self.run_dir / "summary.json").write_text('{"result": "pass"}\n')
        self.assertIsNone(publish_decision(self.run_dir, record(candidate="build-421")))
        statement = json.loads((self.run_dir / STATEMENT_FILE).read_text())
        expected = hashlib.sha256(b'{"result": "pass"}\n').hexdigest()
        self.assertEqual(statement["subject"][0]["digest"]["sha256"], expected)

    def test_unwritable_statement_blocks_only_a_signed_decision(self):
        self.assertIsNone(publish_decision(self.run_dir, record(candidate="build-421")))
        self.assertFalse((self.run_dir / STATEMENT_FILE).exists())
        signer = FakeSigner()
        problem = publish_decision(self.run_dir, record(candidate="build-421"), signer)
        self.assertIn("decision statement not written", problem)
        self.assertEqual(signer.signed, [])

    def test_signing_failure_is_reported_and_writes_no_bundle(self):
        for error in (GateError("no credential"), SignatureUnavailableError(MISSING_SIGNER)):
            with self.subTest(str(error)):
                problem = publish_decision(self.run_dir, record(), FakeSigner(error))
                self.assertEqual(problem, f"decision not signed: {error}")
                self.assertFalse((self.run_dir / BUNDLE).exists())


class Scorer:
    def __init__(self, scores, results):
        self.scores, self.results = scores, results

    def lint(self, _workspace, log):
        log.write_text("")

    def score(self, _workspace, log, dump, results):
        log.write_text("")
        dump.write_text(json.dumps({"scores": self.scores}))
        results.write_text("".join(json.dumps(row) + "\n" for row in self.results))


class GateSigningTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.policy = self.root / "policy.json"
        self.policy.write_text(
            json.dumps({"version": 1, "decisions": {"merge": {"EVAL-001": FINGERPRINT}}})
        )

    def gate(self, signer, outcome="pass"):
        request = GateRequest(
            workspace=self.root,
            policy=self.policy,
            decision="merge",
            candidate=DIGEST,
            environment=ENVIRONMENT,
            log_dir=self.root / "logs",
        )
        scorer = Scorer(
            [score("EVAL-001", int(outcome == "pass"))],
            [receipt("EVAL-001", outcome, candidate=DIGEST)],
        )
        return verify_gate(request, scorer, signer=signer)

    def test_signed_pass_writes_statement_and_bundle(self):
        signer = FakeSigner()
        result = self.gate(signer)
        self.assertEqual(result.status, 0, result.diagnostics)
        statement = (result.run_dir / STATEMENT_FILE).read_bytes()
        self.assertEqual(signer.signed, [statement])
        predicate = json.loads(statement)["predicate"]
        self.assertEqual(predicate["exit_status"], 0)
        self.assertEqual(
            predicate["evaluations"],
            [{"id": "EVAL-001", "status": "pass", "fingerprint": FINGERPRINT}],
        )
        self.assertTrue((result.run_dir / BUNDLE).is_file())

    def test_contradiction_is_attested_as_such(self):
        result = self.gate(FakeSigner(), outcome="fail")
        self.assertEqual(result.status, 1)
        predicate = json.loads((result.run_dir / STATEMENT_FILE).read_text())["predicate"]
        self.assertEqual(predicate["exit_status"], 1)

    def test_signing_failure_makes_a_pass_incomplete(self):
        result = self.gate(FakeSigner(GateError("no ambient OIDC credential")))
        self.assertEqual(result.status, 2)
        self.assertEqual(
            [(item.ident, item.message) for item in result.diagnostics],
            [("@gate", "decision not signed: no ambient OIDC credential")],
        )

    def test_unsigned_gate_still_writes_the_statement(self):
        result = self.gate(None)
        self.assertEqual(result.status, 0)
        self.assertTrue((result.run_dir / STATEMENT_FILE).is_file())
        self.assertFalse((result.run_dir / BUNDLE).exists())


class FakeContext:
    def __init__(self):
        self.signed = []

    @contextmanager
    def signer(self, token, *, cache):
        self.token, self.cache = token, cache
        yield self

    def sign_dsse(self, statement):
        self.signed.append(statement)
        return SimpleNamespace(to_json=lambda: '{"bundle": true}')


class SignerGatewayTests(unittest.TestCase):
    def statement(self):
        return json.dumps(decision_statement(record(), None)).encode()

    def test_signs_the_statement_as_in_toto_dsse(self):
        context = FakeContext()
        signer = SigstoreSigner(credential=lambda: "raw-token", signing_context=lambda: context)
        with patch("sigstore.oidc.IdentityToken", lambda raw: f"token:{raw}"):
            self.assertEqual(signer.sign_statement(self.statement()), '{"bundle": true}')
        self.assertEqual((context.token, context.cache), ("token:raw-token", False))
        (statement,) = context.signed
        self.assertEqual(statement._contents, self.statement())  # noqa: SLF001

    def test_missing_credential_extra_and_bad_tokens_fail_closed(self):
        never = SigstoreSigner(
            credential=lambda: None, signing_context=lambda: self.fail("no network")
        )
        with self.assertRaisesRegex(GateError, "no ambient OIDC credential"):
            never.sign_statement(self.statement())
        self.assertIn("id-token", NO_CREDENTIAL)
        malformed = SigstoreSigner(credential=lambda: "not-a-jwt", signing_context=FakeContext)
        with self.assertRaisesRegex(GateError, "decision signing failed"):
            malformed.sign_statement(self.statement())
        with (
            patch("sigstore.oidc.IdentityToken", lambda raw: raw),
            self.assertRaisesRegex(GateError, "decision signing failed: malformed in-toto"),
        ):
            SigstoreSigner(credential=lambda: "t", signing_context=FakeContext).sign_statement(
                b"{}"
            )
        with (
            patch.dict(sys.modules, {"sigstore.dsse": None}),
            self.assertRaises(SignatureUnavailableError) as raised,
        ):
            never.sign_statement(self.statement())
        self.assertEqual(str(raised.exception), MISSING_SIGNER)

    def test_credential_detection_errors_are_reported(self):
        from sigstore.oidc import IdentityError  # noqa: PLC0415

        def detect():
            raise IdentityError("ambiguous credentials")

        signer = SigstoreSigner(credential=detect, signing_context=FakeContext)
        with self.assertRaisesRegex(GateError, "could not detect an OIDC credential"):
            signer.sign_statement(self.statement())


def without_sigstore(root):
    """Return an environment whose ``sigstore`` import fails, as without the optional extra."""
    shim = root / "shim" / "sigstore"
    shim.mkdir(parents=True)
    (shim / "__init__.py").write_text("raise ImportError('sigstore is not installed')\n")
    return {
        **os.environ,
        "PYTHONPATH": os.pathsep.join([str(shim.parent), os.environ.get("PYTHONPATH", "")]),
    }


class GateCliTests(GateCase):
    def run_dir(self):
        (run,) = self.logs.iterdir()
        return run

    def test_every_run_writes_the_same_statement(self):
        self.write_policy("EVAL-001")
        passing = ([score("EVAL-001", 1)], [receipt("EVAL-001", "pass")])
        self.assert_status(self.gate(*passing), 0)
        first = self.run_dir()
        statement = json.loads((first / STATEMENT_FILE).read_text())
        summary = hashlib.sha256((first / "summary.json").read_bytes()).hexdigest()
        self.assertEqual(
            statement["subject"], [{"name": "summary.json", "digest": {"sha256": summary}}]
        )
        self.assertEqual(statement["predicate"]["candidate"], "build-421")
        self.logs = self.root / "second-logs"
        self.assert_status(self.gate(*passing), 0)
        self.assertEqual(
            (self.run_dir() / STATEMENT_FILE).read_bytes(), (first / STATEMENT_FILE).read_bytes()
        )

    def test_sign_decision_without_the_extra_is_incomplete(self):
        self.write_policy("EVAL-001")
        with patch.dict(os.environ, without_sigstore(self.root)):
            result = self.gate(
                [score("EVAL-001", 1)],
                [receipt("EVAL-001", "pass")],
                scope_flags=("--sign-decision",),
            )
        self.assertEqual(result.returncode, 2, result.stderr)
        self.assertIn(f"@gate incomplete - decision not signed: {MISSING_SIGNER}", result.stderr)
        self.assertFalse((self.run_dir() / BUNDLE).exists())


class SystemsStatementTests(SystemsCase):
    def test_systems_run_attests_every_selected_system(self):
        result = self.run_gate("--system", "billing")
        self.assertEqual(result.returncode, 0, result.stderr)
        (run,) = self.logs.iterdir()
        predicate = json.loads((run / STATEMENT_FILE).read_text())["predicate"]
        self.assertEqual(predicate["decision"], "systems")
        self.assertEqual(
            [item["id"] for item in predicate["evaluations"]], ["billing/billing-eval"]
        )
        self.assertEqual(list(predicate["policies"]), ["billing"])
        self.assertTrue(predicate["policy_digest"].startswith("sha256:"))
        self.assertTrue((run / "billing").is_dir())

    def test_systems_sign_decision_without_the_extra_is_incomplete(self):
        with patch.dict(os.environ, without_sigstore(self.root)):
            result = self.run_gate("--system", "billing", "--sign-decision")
        self.assertEqual(result.returncode, 2, result.stderr)
        self.assertIn(f"@gate incomplete - decision not signed: {MISSING_SIGNER}", result.stderr)


if __name__ == "__main__":
    unittest.main()
