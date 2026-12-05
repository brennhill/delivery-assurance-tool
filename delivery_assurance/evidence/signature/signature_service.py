"""Construct the attestation verifier that checks signed evidence."""

from delivery_assurance.evidence.signature.gateways.sigstore import SigstoreVerifier
from delivery_assurance.evidence.signature.signature_domain import AttestationVerifier


def sigstore_verifier() -> AttestationVerifier:
    """Return the Sigstore verifier; it reports a missing ``sigstore`` extra as an incomplete check."""
    return SigstoreVerifier()
