"""Optional approvers make each counted approval need a Sigstore signature by a declared identity.

Bead dat-prd.10: without ``approvers`` nothing changes; with them, unsigned, unverifiable or
wrong-identity approvals are invalid (exit 1) and a missing verifier is incomplete (exit 2).
"""

import contextlib
import io
import json
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from sigstore.errors import VerificationError

from delivery_assurance.evidence.signature.gateways.sigstore import MISSING, SigstoreVerifier
from delivery_assurance.evidence.signature.signature_domain import SignatureUnavailableError
from delivery_assurance.gating.policy.policy_domain import SignerIdentity, approver_identities
from delivery_assurance.gating.policy_change.policy_change_cli import policy_change_cli_main
from delivery_assurance.gating.policy_change.policy_change_service import (
    ChangeKind,
    canonical_approval,
    diff_policies,
)
from delivery_assurance.platform.documents import GateError

A = "sha256:" + "a" * 64
OWNER = {"identity": "owner@example.invalid", "issuer": "https://issuer.example.invalid"}
DEPUTY = {"identity": "deputy@example.invalid", "issuer": "https://issuer.example.invalid"}
APPROVAL = {
    "change": "remove merge/E2",
    "approver": "Owner",
    "date": "2026-12-05",
    "record": "https://example.invalid/r/1",
}
BEFORE = {"version": 1, "decisions": {"merge": {"E1": A, "E2": A}}}
AFTER = {"version": 1, "decisions": {"merge": {"E1": A}}}


class SignedBy:
    """Accept a bundle whose content names the identity that signed exactly ``message``."""

    def __init__(self):
        self.calls = []

    def verify_message(self, message, bundle, signers):
        self.calls.append((message, bundle.name, signers))
        signed = json.loads(bundle.read_text())
        if signed["message"] != message.decode():
            return "signature verification failed: the signature is over a different record"
        if signed["identity"] not in {signer.identity for signer in signers}:
            return "signature verification failed: 0 of 1 policies succeeded"
        return None


class ApproverTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.verifier = SignedBy()

    def sign(self, record, identity=OWNER["identity"], name="approval.sigstore.json"):
        message = canonical_approval(record).decode()
        (self.root / name).write_text(json.dumps({"message": message, "identity": identity}))
        return {**record, "bundle": name}

    def diff(self, before, after, verifier="default"):
        verifier = self.verifier if verifier == "default" else verifier
        return diff_policies(before, after, self.root, None, verifier)

    def test_without_approvers_approvals_are_unchanged(self):
        diff = self.diff(BEFORE, {**AFTER, "approvals": [APPROVAL]})
        self.assertEqual((diff.unapproved, diff.invalid_approvals), ([], []))
        ignored = self.diff(BEFORE, {**AFTER, "approvals": [{**APPROVAL, "bundle": "absent"}]})
        self.assertEqual((ignored.unapproved, ignored.invalid_approvals), ([], []))
        self.assertEqual(self.verifier.calls, [])

    def test_signed_approval_by_a_declared_approver_counts(self):
        signed = self.sign(APPROVAL)
        before = {**BEFORE, "approvers": [OWNER, DEPUTY]}
        diff = self.diff(before, {**AFTER, "approvers": [OWNER, DEPUTY], "approvals": [signed]})
        self.assertEqual((diff.unapproved, diff.invalid_approvals), ([], []))
        ((message, bundle, signers),) = self.verifier.calls
        self.assertEqual(message, canonical_approval(APPROVAL))
        self.assertEqual(bundle, "approval.sigstore.json")
        self.assertEqual(
            signers, (SignerIdentity(**OWNER), SignerIdentity(**DEPUTY)), "declared order"
        )

    def test_unsigned_missing_wrong_identity_and_tampered_approvals_are_invalid(self):
        policy = {**AFTER, "approvers": [OWNER]}
        before = {**BEFORE, "approvers": [OWNER]}
        tampered = {**self.sign(APPROVAL), "approver": "Someone else"}
        cases = [
            (APPROVAL, "is unsigned, the policy requires a bundle"),
            ({**APPROVAL, "bundle": "missing.json"}, "bundle missing.json not found"),
            (self.sign(APPROVAL, identity="intruder@example.invalid"), "0 of 1 policies"),
            (tampered, "over a different record"),
            ({**APPROVAL, "bundle": " "}, "needs change, approver"),
        ]
        for record, message in cases:
            with self.subTest(message):
                diff = self.diff(before, {**policy, "approvals": [record]})
                self.assertEqual(diff.unapproved, ["remove merge/E2"])
                (problem,) = diff.invalid_approvals
                self.assertIn(message, problem)
                if "needs change" not in message:
                    self.assertIn("approval 0 (remove merge/E2)", problem)

    def test_baseline_approvers_apply_so_a_change_cannot_approve_itself(self):
        intruder = {"identity": "intruder@example.invalid", "issuer": OWNER["issuer"]}
        swap = {
            "change": "change approvers",
            **{k: v for k, v in APPROVAL.items() if k != "change"},
        }
        signed = self.sign(swap, identity=intruder["identity"])
        before = {**BEFORE, "approvers": [OWNER]}
        diff = self.diff(before, {**BEFORE, "approvers": [intruder], "approvals": [signed]})
        self.assertEqual(diff.unapproved, ["change approvers"])
        self.assertIn("0 of 1 policies", diff.invalid_approvals[0])
        approved = self.sign(swap)
        diff = self.diff(before, {**BEFORE, "approvers": [intruder], "approvals": [approved]})
        self.assertEqual((diff.unapproved, diff.invalid_approvals), ([], []))

    def test_new_approvers_apply_when_the_baseline_has_none(self):
        signed = self.sign(APPROVAL, identity=DEPUTY["identity"])
        diff = self.diff(BEFORE, {**AFTER, "approvers": [OWNER], "approvals": [signed]})
        self.assertEqual(diff.unapproved, ["remove merge/E2"])
        diff = self.diff(BEFORE, {**AFTER, "approvers": [DEPUTY], "approvals": [signed]})
        self.assertEqual((diff.unapproved, diff.invalid_approvals), ([], []))

    def test_baseline_approvals_are_not_verified_again(self):
        old = {**APPROVAL, "change": "remove merge/E0"}
        before = {**BEFORE, "approvers": [OWNER], "approvals": [old]}
        diff = self.diff(before, {**before, "approvals": [old]})
        self.assertEqual((diff.unapproved, diff.invalid_approvals), ([], []))
        self.assertEqual(self.verifier.calls, [])

    def test_required_signatures_without_a_verifier_are_unusable(self):
        policy = {**AFTER, "approvers": [OWNER], "approvals": [self.sign(APPROVAL)]}
        with self.assertRaisesRegex(GateError, "no signature verifier is available"):
            self.diff(BEFORE, policy, verifier=None)

    def test_approvers_changes_are_classified(self):
        def kinds(before, after):
            return {(item.kind, item.change) for item in self.diff(before, after).changes}

        self.assertEqual(
            kinds(AFTER, {**AFTER, "approvers": [OWNER]}),
            {(ChangeKind.STRENGTHENING, "require signed approvals")},
        )
        self.assertEqual(
            kinds({**AFTER, "approvers": [OWNER]}, AFTER),
            {(ChangeKind.WEAKENING, "stop requiring signed approvals")},
        )
        changed = [
            ([OWNER], [DEPUTY]),
            ([OWNER], [OWNER, DEPUTY]),
            ([OWNER, DEPUTY], [OWNER]),
            ([OWNER, DEPUTY], [DEPUTY, OWNER]),
        ]
        for before, after in changed:
            with self.subTest(before=before, after=after):
                self.assertEqual(
                    kinds({**AFTER, "approvers": before}, {**AFTER, "approvers": after}),
                    {(ChangeKind.WEAKENING, "change approvers")},
                )
        self.assertEqual(
            kinds({**AFTER, "approvers": [OWNER]}, {**AFTER, "approvers": [OWNER]}), set()
        )


class ParsingTests(unittest.TestCase):
    def test_approver_identities(self):
        self.assertIsNone(approver_identities({"version": 1}))
        self.assertIsNone(approver_identities([]))
        self.assertEqual(approver_identities({"approvers": [OWNER]}), (SignerIdentity(**OWNER),))
        invalid = [
            [],
            {},
            [OWNER, {"identity": "x"}],
            [{**OWNER, "extra": "y"}],
            [{"identity": " ", "issuer": "i"}],
            [{"identity": "i", "issuer": 3}],
            ["owner"],
        ]
        for approvers in invalid:
            with self.subTest(approvers=approvers), self.assertRaisesRegex(GateError, "approvers"):
                approver_identities({"approvers": approvers})

    def test_canonical_approval_drops_bundle_sorts_and_compacts(self):
        record = {
            "record": "r",
            "date": "2026-12-05",
            "change": "c",
            "approver": "Ä",
            "bundle": "b",
        }
        self.assertEqual(
            canonical_approval(record),
            b'{"approver":"\\u00c4","change":"c","date":"2026-12-05","record":"r"}',
        )
        self.assertEqual(
            canonical_approval(record), canonical_approval(dict(reversed(record.items())))
        )


class MessageGatewayTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.bundle = Path(temporary.name) / "approval.sigstore.json"
        self.bundle.write_text("{}")

    def verify(self, signers, error=None):
        calls = []

        def verify_artifact(message, _bundle, policy):
            calls.append((message, policy))
            if error is not None:
                raise error

        verifier = SigstoreVerifier(
            verifier_factory=lambda **_: SimpleNamespace(verify_artifact=verify_artifact)
        )
        with patch("sigstore.models.Bundle.from_json", return_value=SimpleNamespace()):
            return verifier.verify_message(b"record", self.bundle, signers), calls

    def test_one_or_any_of_several_identities(self):
        problem, ((message, policy),) = self.verify((SignerIdentity(**OWNER),))
        self.assertEqual((problem, message), (None, b"record"))
        self.assertEqual(policy._identity, OWNER["identity"])  # noqa: SLF001
        problem, ((_, policy),) = self.verify((SignerIdentity(**OWNER), SignerIdentity(**DEPUTY)))
        self.assertIsNone(problem)
        self.assertEqual(type(policy).__name__, "AnyOf")
        problem, _ = self.verify((SignerIdentity(**OWNER),), VerificationError("wrong identity"))
        self.assertEqual(problem, "signature verification failed: wrong identity")
        self.assertEqual(self.verify(())[0], "no signer identity is declared")

    def test_missing_extra_is_unavailable(self):
        verifier = SigstoreVerifier(verifier_factory=lambda **_: self.fail("no network"))
        with (
            patch.dict(sys.modules, {"sigstore.models": None}),
            self.assertRaisesRegex(SignatureUnavailableError, "install"),
        ):
            verifier.verify_message(b"record", self.bundle, (SignerIdentity(**OWNER),))
        self.assertIn("sigstore", MISSING)


class CliTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.policy = self.root / "policy.json"
        self.lock = self.root / "policy.lock.json"
        self.lock.write_text(json.dumps({"version": 1, "policy": {**BEFORE, "approvers": [OWNER]}}))

    def run_tool(self, policy, verifier=None):
        self.policy.write_text(json.dumps(policy))
        stderr = io.StringIO()
        target = "delivery_assurance.gating.policy_change.policy_change_cli.message_verifier"
        with contextlib.redirect_stderr(stderr), patch(target, return_value=verifier or SignedBy()):
            status = policy_change_cli_main(
                ["--policy", str(self.policy), "--lock", str(self.lock)]
            )
        return status, stderr.getvalue()

    def test_unsigned_approval_exits_1(self):
        status, stderr = self.run_tool({**AFTER, "approvers": [OWNER], "approvals": [APPROVAL]})
        self.assertEqual(status, 1)
        self.assertIn("invalid approval - approval 0 (remove merge/E2) is unsigned", stderr)
        self.assertIn("weakening remove merge/E2 - needs approval", stderr)

    def test_missing_extra_exits_2(self):
        (self.root / "b.json").write_text("{}")
        policy = {**AFTER, "approvers": [OWNER], "approvals": [{**APPROVAL, "bundle": "b.json"}]}
        never = SigstoreVerifier(verifier_factory=lambda **_: self.fail("no network"))
        with patch.dict(sys.modules, {"sigstore.models": None}):
            status, stderr = self.run_tool(policy, never)
        self.assertEqual(status, 2)
        self.assertIn(MISSING, stderr)

    def test_malformed_approvers_exit_2(self):
        status, stderr = self.run_tool({**AFTER, "approvers": []})
        self.assertEqual(status, 2)
        self.assertIn("policy approvers must list", stderr)


if __name__ == "__main__":
    unittest.main()
