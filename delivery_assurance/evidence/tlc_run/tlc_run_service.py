"""Check the pinned TLC JAR, then run a trusted finite model and classify the result."""

import dataclasses
import hashlib
from pathlib import Path

from delivery_assurance.evidence.tlc_run.gateways.tlc_process import run_tlc
from delivery_assurance.evidence.tlc_run.tlc_run_domain import TLC_SHA256, TlcRun, tlc_verdict


def evaluate_tlc(run: TlcRun) -> tuple[int, str, Path]:
    """Return the gate status, detail and log; raise ``ValueError`` for an unpinned JAR."""
    with run.jar.open("rb") as jar:
        if hashlib.file_digest(jar, "sha256").hexdigest() != TLC_SHA256:
            raise ValueError("TLC JAR digest does not match the pinned 1.8.0 release")
    log, exit_code = run_tlc(
        dataclasses.replace(
            run, model=run.model.resolve(strict=True), config=run.config.resolve(strict=True)
        )
    )
    status, detail = tlc_verdict(exit_code)
    return status, detail, log
