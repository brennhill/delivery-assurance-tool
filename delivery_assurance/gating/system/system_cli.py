"""Select and verify independently rooted TSF graphs for an application."""

from pathlib import Path

from delivery_assurance.evidence.signature.signature_service import (
    sigstore_signer,
    sigstore_verifier,
)
from delivery_assurance.gating.gate.gate_service import GATE, trudag_scorer
from delivery_assurance.gating.system.system_service import SystemsRequest, verify_systems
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
from delivery_assurance.platform.git import GitCli
from delivery_assurance.platform.process import Deadline


def system_cli_main(argv: list[str]) -> int:
    parser = GateParser(prog="delivery-assurance systems", description=__doc__, allow_abbrev=False)
    parser.add_argument(
        "--plan", required=True, type=Path, help="trusted application system plan JSON"
    )
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--all", action="store_true", help="verify every system")
    mode.add_argument(
        "--system", action="append", help="verify an explicit system, repeat to select several"
    )
    mode.add_argument("--base", help="verify systems affected since this full Git commit ID")
    parser.add_argument("--repo", type=Path, help="Git source repository for affected mode")
    parser.add_argument(
        "--candidate", required=True, type=nonblank, help="expected candidate identity"
    )
    parser.add_argument("--artifact-digest", type=sha256_digest, help="expected release artifact")
    parser.add_argument("--runner-digest", type=sha256_digest, help="expected runner spec digest")
    parser.add_argument(
        "--sensitivity-receipts",
        type=Path,
        help="protected sensitivity receipt directory with one subdirectory per system",
    )
    parser.add_argument(
        "--source-root",
        type=Path,
        help="checkout that patch faults and generated mutants must match "
        "(default: the Git checkout containing the policy)",
    )
    parser.add_argument(
        "--environment", required=True, type=nonblank, help="expected verification environment"
    )
    parser.add_argument(
        "--log-dir", required=True, type=Path, help="parent directory for run evidence"
    )
    parser.add_argument("--trudag", default="trudag", help="trusted trudag executable")
    parser.add_argument(
        "--sign-decision",
        action="store_true",
        help="sign the decision statement with Sigstore keyless signing (ambient CI identity)",
    )
    add_limits(parser, "command")
    args = parser.parse_args(argv)
    deadline = Deadline(args.deadline)
    try:
        executable = resolve_executable(args.trudag)
    except GateError as error:
        report(GATE, INCOMPLETE, str(error))
        return INCOMPLETE
    result = verify_systems(
        SystemsRequest(
            plan=args.plan,
            candidate=args.candidate,
            environment=args.environment,
            log_dir=args.log_dir,
            systems=tuple(args.system or ()),
            base=args.base,
            repo=args.repo,
            artifact_digest=args.artifact_digest,
            runner_digest=args.runner_digest,
            sensitivity_receipts=args.sensitivity_receipts,
            source_root=args.source_root,
        ),
        GitCli(args.timeout, deadline),
        trudag_scorer(executable, args.timeout, deadline),
        sigstore_verifier(),
        sigstore_signer() if args.sign_decision else None,
    )
    report_all(result.diagnostics)
    return result.status
