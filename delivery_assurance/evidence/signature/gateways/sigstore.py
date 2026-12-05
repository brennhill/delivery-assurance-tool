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

from delivery_assurance.gating.policy.policy_domain import SignerIdentity

if TYPE_CHECKING:
    from sigstore.verify import Verifier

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


@dataclass(frozen=True)
class SigstoreVerifier:
    offline: bool = False
    verifier_factory: Callable[..., "Verifier"] = _production

    def verify(self, evidence: Path, bundle: Path, signer: SignerIdentity) -> str | None:
        try:
            from sigstore.errors import Error  # noqa: PLC0415
            from sigstore.models import Bundle  # noqa: PLC0415
            from sigstore.verify.policy import Identity  # noqa: PLC0415
        except ImportError:
            return MISSING
        try:
            raw = _read(bundle, BUNDLE_LIMIT_BYTES)
            content = _read(evidence, EVIDENCE_LIMIT_BYTES)
            document = json.loads(raw)
            parsed = Bundle.from_json(raw)
            verifier = self.verifier_factory(offline=self.offline)
            policy = Identity(identity=signer.identity, issuer=signer.issuer)
            if isinstance(document, dict) and "dsseEnvelope" in document:
                payload_type, payload = verifier.verify_dsse(parsed, policy)
                return _statement_problem(
                    payload_type, payload, hashlib.sha256(content).hexdigest()
                )
            verifier.verify_artifact(content, parsed, policy)
        except (Error, OSError, ValueError) as error:
            return f"signature verification failed: {error}"
        return None


def _read(path: Path, limit: int) -> bytes:
    with path.open("rb") as stream:
        data = stream.read(limit + 1)
    if len(data) > limit:
        raise ValueError(f"{path.name} exceeds {limit} bytes")
    return data
