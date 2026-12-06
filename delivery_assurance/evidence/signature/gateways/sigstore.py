"""Verify Sigstore bundles for evidence records: plain signatures or in-toto attestations.

``sigstore`` is an optional dependency (``delivery-assurance-tool[sigstore]``); it is imported only
when a policy requires signed evidence.
"""

import hashlib
import json
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING

from delivery_assurance.evidence.signature.signature_domain import SignatureUnavailableError
from delivery_assurance.gating.policy.policy_domain import SignerIdentity

if TYPE_CHECKING:
    from sigstore.verify import Verifier
    from sigstore.verify.policy import VerificationPolicy

BUNDLE_LIMIT_BYTES = 1024 * 1024
EVIDENCE_LIMIT_BYTES = 16 * 1024 * 1024
IN_TOTO_PAYLOAD = "application/vnd.in-toto+json"
IN_TOTO_STATEMENTS = ("https://in-toto.io/Statement/v1", "https://in-toto.io/Statement/v0.1")
MISSING = "install delivery-assurance-tool[sigstore] to verify signed evidence"


def _production(*, offline: bool) -> "Verifier":
    from sigstore.verify import Verifier  # noqa: PLC0415

    return Verifier.production(offline=offline)


def _statement_problem(payload_type: str, payload: bytes, digest: str) -> str | None:
    if payload_type != IN_TOTO_PAYLOAD:
        return f"attestation payload type {payload_type!r} is not an in-toto statement"
    try:
        statement = json.loads(payload)
    except ValueError:
        return "attestation payload is not JSON"
    if not isinstance(statement, dict) or statement.get("_type") not in IN_TOTO_STATEMENTS:
        return "attestation payload is not an in-toto statement"
    subjects = statement.get("subject")
    if not isinstance(subjects, list) or not any(
        isinstance(subject, dict)
        and isinstance(subject.get("digest"), dict)
        and subject["digest"].get("sha256") == digest
        for subject in subjects
    ):
        return "attestation does not name this evidence record as a subject"
    return None


def _identity_policy(signers: tuple[SignerIdentity, ...]) -> "VerificationPolicy":
    from sigstore.verify.policy import AnyOf, Identity  # noqa: PLC0415

    policies = [Identity(identity=item.identity, issuer=item.issuer) for item in signers]
    return policies[0] if len(policies) == 1 else AnyOf(list(policies))


@dataclass(frozen=True)
class SigstoreVerifier:
    offline: bool = False
    verifier_factory: Callable[..., "Verifier"] = _production

    def verify(self, evidence: Path, bundle: Path, signer: SignerIdentity) -> str | None:
        try:
            from sigstore.errors import Error  # noqa: PLC0415
            from sigstore.models import Bundle  # noqa: PLC0415
        except ImportError:
            return MISSING
        try:
            raw = _read(bundle, BUNDLE_LIMIT_BYTES)
            content = _read(evidence, EVIDENCE_LIMIT_BYTES)
            document = json.loads(raw)
            parsed = Bundle.from_json(raw)
            verifier = self.verifier_factory(offline=self.offline)
            policy = _identity_policy((signer,))
            if isinstance(document, dict) and "dsseEnvelope" in document:
                payload_type, payload = verifier.verify_dsse(parsed, policy)
                return _statement_problem(
                    payload_type, payload, hashlib.sha256(content).hexdigest()
                )
            verifier.verify_artifact(content, parsed, policy)
        except (Error, OSError, ValueError) as error:
            return f"signature verification failed: {error}"
        return None

    def verify_statement(self, statement: Path, bundle: Path, signer: SignerIdentity) -> str | None:
        """Verify a DSSE bundle whose payload is byte-for-byte the statement file."""
        try:
            from sigstore.errors import Error  # noqa: PLC0415
            from sigstore.models import Bundle  # noqa: PLC0415
        except ImportError:
            return MISSING
        try:
            content = _read(statement, BUNDLE_LIMIT_BYTES)
            parsed = Bundle.from_json(_read(bundle, BUNDLE_LIMIT_BYTES))
            verifier = self.verifier_factory(offline=self.offline)
            payload_type, payload = verifier.verify_dsse(parsed, _identity_policy((signer,)))
        except (Error, OSError, ValueError) as error:
            return f"signature verification failed: {error}"
        if payload_type != IN_TOTO_PAYLOAD:
            return f"bundle payload type {payload_type!r} is not an in-toto statement"
        if payload != content:
            return "the signed statement differs from the statement file"
        return None

    def verify_message(
        self, message: bytes, bundle: Path, signers: tuple[SignerIdentity, ...]
    ) -> str | None:
        """Verify a message-signature bundle over ``message`` by any one of ``signers``."""
        try:
            from sigstore.errors import Error  # noqa: PLC0415
            from sigstore.models import Bundle  # noqa: PLC0415
        except ImportError:
            raise SignatureUnavailableError(MISSING) from None
        if not signers:
            return "no signer identity is declared"
        try:
            parsed = Bundle.from_json(_read(bundle, BUNDLE_LIMIT_BYTES))
            verifier = self.verifier_factory(offline=self.offline)
            verifier.verify_artifact(message, parsed, _identity_policy(signers))
        except (Error, OSError, ValueError) as error:
            return f"signature verification failed: {error}"
        return None


def _read(path: Path, limit: int) -> bytes:
    with path.open("rb") as stream:
        data = stream.read(limit + 1)
    if len(data) > limit:
        raise ValueError(f"{path.name} exceeds {limit} bytes")
    return data
