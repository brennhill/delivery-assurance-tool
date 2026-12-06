"""Run a trusted finite TLA+ evaluation with a pinned TLC release."""

import time
from pathlib import Path

from delivery_assurance.evidence.tlc_run.tlc_run_domain import TlcRun
from delivery_assurance.evidence.tlc_run.tlc_run_service import evaluate_tlc
from delivery_assurance.platform.arguments import GateParser, positive_int, report
from delivery_assurance.platform.documents import INCOMPLETE


def tlc_run_cli_main(argv: list[str]) -> int:
    parser = GateParser(prog="delivery-assurance tlc", description=__doc__, allow_abbrev=False)
    for name in ("model", "config", "jar", "log-dir"):
        parser.add_argument(f"--{name}", type=Path, required=True)
    parser.add_argument("--java", default="java")
    parser.add_argument("--timeout", type=positive_int, default=60)
    args = parser.parse_args(argv)
    started = time.monotonic()
    status, detail, log = INCOMPLETE, "", None
    try:
        status, detail, log = evaluate_tlc(
            TlcRun(args.model, args.config, args.jar, args.log_dir, args.java, args.timeout)
        )
    except (OSError, ValueError) as error:
        detail = str(error)
    message = f"{detail} ({time.monotonic() - started:.2f}s)"
    if status == 0:
        print(f"{args.model.name} pass - {message} (log {log})")
    else:
        report(args.model.name, status, message, log)
    return status
