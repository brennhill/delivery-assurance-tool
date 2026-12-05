"""Construct the Sigstore verifier and signer that check and sign attestations."""

from delivery_assurance.evidence.signature.gateways.sigstore import SigstoreVerifier
from delivery_assurance.evidence.signature.gateways.sigstore_signer import SigstoreSigner
from delivery_assurance.evidence.signature.signature_domain import (
    AttestationVerifier,
    MessageVerifier,
    StatementSigner,
    StatementVerifier,
)


def sigstore_verifier() -> AttestationVerifier:
    """Return the Sigstore verifier; it reports a missing ``sigstore`` extra as an incomplete check."""
    return SigstoreVerifier()


def statement_verifier() -> StatementVerifier:
    """Return the Sigstore verifier for a signed decision statement."""
    return SigstoreVerifier()


def message_verifier() -> MessageVerifier:
    """Return the Sigstore verifier for signed approval records."""
    return SigstoreVerifier()


def sigstore_signer() -> StatementSigner:
    """Return the keyless signer that uses the CI's ambient OIDC credential."""
    return SigstoreSigner()
