"""Require evidence records signed by an approved identity when the policy asks for it.

The core only defines the boundary; ``gateways.sigstore`` verifies Sigstore bundles and
``gateways.sigstore_signer`` signs decision statements. Both need the optional ``sigstore`` extra.
Each evidence record is accompanied by a bundle at ``<record>.sigstore.json``.
"""

from pathlib import Path
from typing import Protocol

from delivery_assurance.gating.policy.policy_domain import SignerIdentity
from delivery_assurance.platform.documents import GateError, read_json

BUNDLE_SUFFIX = ".sigstore.json"
RECORD_LIMIT_BYTES = 1024 * 1024
BOUND_FIELDS = ("id", "candidate", "fingerprint", "environment", "outcome")
"""Fields the signed record must state with the same values as the validator result."""


class SignatureUnavailableError(GateError):
    """Signatures cannot be checked or made at all, for example without the ``sigstore`` extra."""


class AttestationVerifier(Protocol):
    def verify(self, evidence: Path, bundle: Path, signer: SignerIdentity) -> str | None:
        """Return why ``bundle`` does not prove ``signer`` signed ``evidence``, or None."""
        ...


class StatementVerifier(Protocol):
    def verify_statement(self, statement: Path, bundle: Path, signer: SignerIdentity) -> str | None:
        """Return why ``bundle`` is not ``signer``'s DSSE envelope of exactly ``statement``."""
        ...


class MessageVerifier(Protocol):
    def verify_message(
        self, message: bytes, bundle: Path, signers: tuple[SignerIdentity, ...]
    ) -> str | None:
        """Return why ``bundle`` is not a signature over ``message`` by one of ``signers``.

        Raises ``SignatureUnavailableError`` when no signature can be checked at all.
        """
        ...


class StatementSigner(Protocol):
    def sign_statement(self, statement: bytes) -> str:
        """Return a Sigstore bundle (JSON) of ``statement`` as an in-toto DSSE envelope.

        Raises ``GateError`` (``SignatureUnavailableError`` without the extra) when it cannot sign.
        """
        ...


def signature_problem(
    evidence: str | None,
    signer: SignerIdentity,
    verifier: AttestationVerifier | None,
    result: dict[str, object] | None = None,
) -> str | None:
    """Check an evidence record against the required signer.

    With ``result``, the signed record must also state the result's evaluation, candidate,
    fingerprint, environment, and outcome, so a validator cannot point a passing result at an
    unrelated record that happens to be signed.
    """
    if verifier is None:
        return "the policy requires signed evidence but no attestation verifier is available"
    if not evidence:
        return "signed evidence requires an evidence record path"
    record = Path(evidence)
    if not record.is_file():
        return f"evidence record {evidence} is not a file, so its signature cannot be checked"
    bundle = record.with_name(record.name + BUNDLE_SUFFIX)
    if not bundle.is_file():
        return f"evidence record {evidence} is unsigned (no {bundle.name})"
    problem = verifier.verify(record, bundle, signer)
    if problem is not None or result is None:
        return problem
    return _binding_problem(record, result)


def _binding_problem(record: Path, result: dict[str, object]) -> str | None:
    try:
        signed = read_json(record, "signed evidence record", max_bytes=RECORD_LIMIT_BYTES)
    except GateError as error:
        return str(error)
    if not isinstance(signed, dict):
        return "the signed evidence record is not a JSON object"
    differing = [field for field in BOUND_FIELDS if signed.get(field) != result.get(field)]
    if differing:
        return "the signed evidence record disagrees with the result on " + ", ".join(differing)
    return None
