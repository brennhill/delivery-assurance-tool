"""Require evidence records signed by an approved identity when the policy asks for it.

The core only defines the boundary; ``adapters.sigstore`` verifies Sigstore bundles and is
installed with the optional ``sigstore`` extra. Each evidence record is accompanied by a bundle
at ``<record>.sigstore.json``.
"""

from pathlib import Path
from typing import Protocol

from delivery_assurance.policy import SignerIdentity

BUNDLE_SUFFIX = ".sigstore.json"


class AttestationVerifier(Protocol):
    def verify(self, evidence: Path, bundle: Path, signer: SignerIdentity) -> str | None:
        """Return why ``bundle`` does not prove ``signer`` signed ``evidence``, or None."""
        ...


def signature_problem(
    evidence: str | None, signer: SignerIdentity, verifier: AttestationVerifier | None
) -> str | None:
    """Check one passing evaluation's evidence record against the required signer."""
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
    return verifier.verify(record, bundle, signer)
