"""Run the trusted TruDAG executable to lint and score a graph for the gate."""

import os
from dataclasses import dataclass
from pathlib import Path

from delivery_assurance.platform.documents import RESULTS_FILE, GateError
from delivery_assurance.platform.process import (
    UNLIMITED,
    Deadline,
    ProcessRequest,
    ProcessStatus,
    run_process,
)


@dataclass(frozen=True)
class TruDagScorer:
    """Lint and score one TSF workspace, as the gate's graph scorer."""

    executable: str
    timeout_seconds: int
    deadline: Deadline = UNLIMITED

    def _run(self, args: tuple[str, ...], workspace: Path, log: Path, results: Path | None) -> None:
        environment: dict[str, str] = {
            key: value for key, value in os.environ.items() if key != RESULTS_FILE
        }
        if results is not None:
            environment = {**environment, RESULTS_FILE: str(results)}
        name = " ".join(args[:2] if args[0] == "manage" else args[:1])
        outcome = run_process(
            ProcessRequest(
                (self.executable, *args), workspace, log, self.timeout_seconds, environment
            ),
            self.deadline,
        )
        if outcome.succeeded:
            return
        if outcome.status is ProcessStatus.LAUNCH_FAILED:
            raise GateError(f"could not run trudag {name} in {str(workspace)!r}")
        detail = outcome.describe(f"trudag {name}")
        suffix = ", inspect the tool log" if outcome.exit_code is not None else ""
        raise GateError(detail + suffix)

    def lint(self, workspace: Path, log: Path) -> None:
        self._run(("manage", "lint", "--fail-on-error"), workspace, log, None)

    def score(self, workspace: Path, log: Path, dump: Path, results: Path) -> None:
        self._run(("score", "--validate", "--dump", str(dump)), workspace, log, results)
