"""Write, sign and verify the in-toto statement of a gate or systems decision."""

from dataclasses import dataclass
from pathlib import Path

from delivery_assurance.evidence.signature.signature_domain import (
    BUNDLE_SUFFIX,
    StatementSigner,
    StatementVerifier,
)
from delivery_assurance.gating.attestation.attestation_domain import (
    SUMMARY_SUBJECT,
    DecisionRecord,
    DecisionVerdict,
    candidate_sha256,
    check_decision_statement,
    decision_statement,
    render_statement,
)
from delivery_assurance.gating.policy.policy_domain import SignerIdentity
from delivery_assurance.platform.digests import file_digest
from delivery_assurance.platform.documents import INCOMPLETE, GateError, publish_text, read_json

STATEMENT_FILE = "decision.intoto.json"
STATEMENT_LIMIT_BYTES = 1024 * 1024


def publish_decision(
    run_dir: Path, record: DecisionRecord, signer: StatementSigner | None = None
) -> str | None:
    """Write ``decision.intoto.json`` beside the summary, and sign it when ``signer`` is given.

    Returns why the decision cannot be signed, or None. Without a signer, a statement that cannot
    be written never changes the decision, as with the summary.
    """
    try:
        summary_sha256 = None
        if candidate_sha256(record.candidate) is None:
            summary_sha256 = file_digest(run_dir / SUMMARY_SUBJECT).removeprefix("sha256:")
        content = render_statement(decision_statement(record, summary_sha256))
        publish_text(run_dir / STATEMENT_FILE, content)
    except (OSError, ValueError) as error:
        return None if signer is None else f"decision statement not written: {error}"
    if signer is None:
        return None
    try:
        bundle = signer.sign_statement(content.encode("utf-8"))
        publish_text(run_dir / (STATEMENT_FILE + BUNDLE_SUFFIX), bundle)
    except (GateError, OSError) as error:
        return f"decision not signed: {error}"
    return None


@dataclass(frozen=True)
class DecisionVerification:
    statement: Path
    bundle: Path
    signer: SignerIdentity
    candidate: str
    decision: str | None = None
    environment: str | None = None
    policy_digest: str | None = None


def verify_decision(request: DecisionVerification, verifier: StatementVerifier) -> DecisionVerdict:
    """Verify the statement's signature, then what it attests for the expected candidate."""
    problem = verifier.verify_statement(request.statement, request.bundle, request.signer)
    if problem is not None:
        return DecisionVerdict(INCOMPLETE, problem)
    try:
        statement = read_json(
            request.statement, "decision statement", max_bytes=STATEMENT_LIMIT_BYTES
        )
    except GateError as error:
        return DecisionVerdict(INCOMPLETE, str(error))
    return check_decision_statement(
        statement,
        request.candidate,
        request.decision,
        environment=request.environment,
        policy_digest=request.policy_digest,
    )
