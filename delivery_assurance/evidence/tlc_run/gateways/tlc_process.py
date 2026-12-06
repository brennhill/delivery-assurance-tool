"""Run the TLC checker in a fresh log directory and return its log and exit status."""

import os
import subprocess
import tempfile
from pathlib import Path

from delivery_assurance.evidence.tlc_run.tlc_run_domain import TlcRun


def run_tlc(run: TlcRun) -> tuple[Path, int | None]:
    """Return the complete log and TLC's exit status, or ``None`` when it timed out."""
    run.log_dir.mkdir(parents=True, exist_ok=True)
    run_dir = Path(tempfile.mkdtemp(prefix="tlc-", dir=run.log_dir)).resolve()
    log = run_dir / "tlc.log"
    executable = str(Path(run.java).resolve()) if os.sep in run.java else run.java
    command = [
        executable, "-cp", str(run.jar.resolve()), "tlc2.TLC", "-noGenerateSpecTE",
        "-workers", "1", "-metadir", str(run_dir / "states"),
        "-config", str(run.config), str(run.model),
    ]  # fmt: skip
    with log.open("wb") as stream:
        try:
            result = subprocess.run(  # noqa: S603 - the trusted operator names the checker.
                command,
                cwd=run.model.parent,
                stdout=stream,
                stderr=subprocess.STDOUT,
                timeout=run.timeout,
                check=False,
            )
        except subprocess.TimeoutExpired:
            return log, None
        except OSError as error:
            stream.write(str(error).encode())
            return log, INCOMPLETE_EXIT
    return log, result.returncode


INCOMPLETE_EXIT = 2
"""Exit status recorded when the checker could not start; it never counts as a violation."""
