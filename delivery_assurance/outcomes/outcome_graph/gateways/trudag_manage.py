"""Run ``trudag manage`` commands that reconcile generated outcome leaves in a staging workspace."""

import tempfile
from dataclasses import dataclass
from pathlib import Path

from delivery_assurance.platform.documents import GateError
from delivery_assurance.platform.process import (
    OutputTooLargeError,
    ProcessRequest,
    ProcessStatus,
    read_bounded,
    run_process,
)

_OUTPUT_LIMIT_BYTES = 1024 * 1024


@dataclass(frozen=True)
class TruDagManage:
    """One trusted TruDAG executable bound to a workspace and a per-command timeout."""

    executable: str
    workspace: Path
    timeout_seconds: int

    def run(self, *args: str) -> str:
        """Return the stripped standard output of ``trudag manage <args>``."""
        with tempfile.TemporaryDirectory(prefix="outcome-trudag-") as temporary:
            stdout, stderr = Path(temporary) / "stdout", Path(temporary) / "stderr"
            outcome = run_process(
                ProcessRequest(
                    (self.executable, "manage", *args),
                    self.workspace,
                    stdout,
                    self.timeout_seconds,
                    stderr_log=stderr,
                )
            )
            if outcome.status is not ProcessStatus.EXITED:
                raise GateError(f"TruDag command failed: {args[0]}")
            try:
                output = read_bounded(stdout, _OUTPUT_LIMIT_BYTES).decode(errors="replace")
                errors = read_bounded(stderr, _OUTPUT_LIMIT_BYTES).decode(errors="replace")
            except OutputTooLargeError as error:
                raise GateError(f"TruDag command failed: {args[0]}: {error}") from error
        if outcome.exit_code != 0:
            raise GateError(f"TruDag {args[0]} failed: {errors.strip()}")
        return output.strip()
