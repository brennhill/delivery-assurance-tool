"""Gate a delivery decision on explicitly required Eclipse TSF evaluations."""

import argparse
from pathlib import Path

from delivery_assurance.evidence.signature.signature_service import (
    sigstore_signer,
    sigstore_verifier,
)
from delivery_assurance.gating.gate.gate_service import (
    GATE,
    GateRequest,
    trudag_scorer,
    verify_gate,
)
from delivery_assurance.platform.arguments import (
    GateParser,
    add_limits,
    nonblank,
    report,
    report_all,
    resolve_executable,
    sha256_digest,
)
from delivery_assurance.platform.documents import INCOMPLETE, GateError
from delivery_assurance.platform.process import Deadline

_OTHER_COMMANDS = """\
Other commands (each accepts --help):
  init                                  scaffold a first setup
  doctor                                diagnose a setup
  systems                               gate several graphs
  criteria                              link criteria to tests
  refresh                               re-emit one criterion after its test changed
  pytest-evidence [init|sensitivity]    produce pytest evidence
  evidence run                          produce evidence from any test command
  tlc                                   run a bounded TLA+ evaluation
  fingerprints                          derive policy digests
  policy-diff                           review weakening policy changes
  verify-decision                       check a signed decision
  outcomes                              admit and compile Outcome Contracts
"""


def gate_cli_main(argv: list[str]) -> int:
    parser = GateParser(
        prog="delivery-assurance",
        description=__doc__,
        allow_abbrev=False,
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog=_OTHER_COMMANDS,
    )
    parser.add_argument("--workspace", required=True, type=Path, help="trusted TSF Git checkout")
    parser.add_argument("--policy", required=True, type=Path, help="trusted versioned policy JSON")
    parser.add_argument(
        "--decision", required=True, type=nonblank, help="policy decision to evaluate"
    )
    parser.add_argument(
        "--candidate", required=True, type=nonblank, help="expected immutable candidate identity"
    )
    parser.add_argument("--artifact-digest", type=sha256_digest, help="expected release artifact")
    parser.add_argument("--runner-digest", type=sha256_digest, help="expected runner spec digest")
    parser.add_argument(
        "--sensitivity-receipts",
        type=Path,
        help="protected sensitivity receipt directory",
    )
    parser.add_argument(
        "--source-root",
        type=Path,
        help="checkout that patch faults and generated mutants must match "
        "(default: the Git checkout containing the policy)",
    )
    parser.add_argument(
        "--environment",
        required=True,
        type=nonblank,
        help="expected verification environment identity",
    )
    parser.add_argument(
        "--log-dir", required=True, type=Path, help="parent directory for per-run logs"
    )
    parser.add_argument(
        "--trudag", default="trudag", help="trusted trudag executable (default: trudag on PATH)"
    )
    parser.add_argument(
        "--sign-decision",
        action="store_true",
        help="sign the decision statement with Sigstore keyless signing (ambient CI identity)",
    )
    add_limits(parser, "trudag command")
    args = parser.parse_args(argv)
    try:
        executable = resolve_executable(args.trudag)
    except GateError as error:
        report(GATE, INCOMPLETE, str(error))
        return INCOMPLETE
    result = verify_gate(
        GateRequest(
            workspace=args.workspace,
            policy=args.policy,
            decision=args.decision,
            candidate=args.candidate,
            environment=args.environment,
            log_dir=args.log_dir,
            artifact_digest=args.artifact_digest,
            runner_digest=args.runner_digest,
            sensitivity_receipts=args.sensitivity_receipts,
            source_root=args.source_root,
        ),
        trudag_scorer(executable, args.timeout, Deadline(args.deadline)),
        attestations=sigstore_verifier(),
        signer=sigstore_signer() if args.sign_decision else None,
    )
    report_all(result.diagnostics)
    return result.status
