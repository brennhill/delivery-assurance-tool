"""Run the trusted TruDAG executable: score a graph for the gate and edit graph items."""

import os
import tempfile
from dataclasses import dataclass, field
from pathlib import Path

from delivery_assurance.adapters.process import (
    UNLIMITED,
    Deadline,
    OutputTooLargeError,
    ProcessRequest,
    ProcessStatus,
    read_bounded,
    run_process,
)
from delivery_assurance.core import RESULTS_FILE, GateError

MANAGE_TIMEOUT_SECONDS = 30
MANAGE_OUTPUT_LIMIT_BYTES = 1024 * 1024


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


class GraphCommandError(Exception):
    """A TruDAG graph edit failed."""


@dataclass(frozen=True)
class TruDagGraph:
    """Inspect and edit items and links in an initialized TruDAG workspace."""

    executable: str
    workspace: Path
    deadline: Deadline = field(default=UNLIMITED, compare=False)

    def manage(self, *args: str, missing: str | None = None) -> str | None:
        """Return command output, or None for a specifically recognized missing item."""
        with tempfile.TemporaryDirectory(prefix="trudag-manage-") as temporary:
            stdout, stderr = Path(temporary) / "stdout", Path(temporary) / "stderr"
            outcome = run_process(
                ProcessRequest(
                    (self.executable, "manage", *args),
                    self.workspace,
                    stdout,
                    MANAGE_TIMEOUT_SECONDS,
                    stderr_log=stderr,
                ),
                self.deadline,
            )
            if outcome.exit_code is None:
                raise GraphCommandError(outcome.describe(f"trudag manage {args[0]}"))
            try:
                output = read_bounded(stdout, MANAGE_OUTPUT_LIMIT_BYTES).decode(errors="replace")
                errors = read_bounded(stderr, MANAGE_OUTPUT_LIMIT_BYTES).decode(errors="replace")
            except OutputTooLargeError as error:
                raise GraphCommandError(f"trudag manage {args[0]} output: {error}") from error
        if outcome.exit_code == 0:
            return output.strip()
        if missing is not None and missing in errors.splitlines():
            return None
        raise GraphCommandError(f"trudag manage {args[0]} failed: {errors.strip()}")

    def has_graph(self) -> bool:
        return (self.workspace / ".dotstop.dot").is_file()

    def item_exists(self, ident: str) -> bool:
        if self.manage("show-item", ident, missing=f"Cannot get non-existent item {ident}") is None:
            return False
        if self.manage("show-item", "--path", ident) != str(
            (self.workspace / f"{ident}.md").resolve()
        ):
            raise GraphCommandError(f"graph item {ident} already refers to another file")
        return True

    def ensure_item(self, ident: str) -> None:
        if not self.item_exists(ident):
            self.manage("add-item", f"{ident}.md")

    def ensure_link(self, claim: str, leaf: str) -> None:
        status = self.manage("show-link", claim, leaf)
        if status == f"{claim} -> {leaf} => UNLINKED":
            self.manage("create-link", claim, leaf)
        elif status != f"{claim} -> {leaf} => LINKED":
            raise GraphCommandError(f"review existing link {claim} -> {leaf}: {status}")
