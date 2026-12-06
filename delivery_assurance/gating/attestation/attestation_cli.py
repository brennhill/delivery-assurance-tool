"""Verify a signed decision statement for a candidate before promoting it."""

from pathlib import Path

from delivery_assurance.evidence.signature.signature_service import statement_verifier
from delivery_assurance.gating.attestation.attestation_service import (
    DecisionVerification,
    verify_decision,
)
from delivery_assurance.gating.policy.policy_domain import SignerIdentity
from delivery_assurance.platform.arguments import GateParser, nonblank, report

DECISION = "@decision"


def attestation_cli_main(argv: list[str]) -> int:
    parser = GateParser(
        prog="delivery-assurance verify-decision", description=__doc__, allow_abbrev=False
    )
    parser.add_argument("--statement", required=True, type=Path, help="decision.intoto.json")
    parser.add_argument("--bundle", required=True, type=Path, help="its Sigstore DSSE bundle")
    parser.add_argument(
        "--identity", required=True, type=nonblank, help="expected signer certificate identity"
    )
    parser.add_argument("--issuer", required=True, type=nonblank, help="expected OIDC issuer")
    parser.add_argument(
        "--candidate", required=True, type=nonblank, help="candidate the decision must cover"
    )
    parser.add_argument("--decision", type=nonblank, help="decision name the statement must name")
    args = parser.parse_args(argv)
    verdict = verify_decision(
        DecisionVerification(
            statement=args.statement,
            bundle=args.bundle,
            signer=SignerIdentity(args.identity, args.issuer),
            candidate=args.candidate,
            decision=args.decision,
        ),
        statement_verifier(),
    )
    if verdict.status:
        report(DECISION, verdict.status, verdict.message)
    return verdict.status
