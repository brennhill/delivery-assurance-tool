"""Read commit diffs and checkout roots with the trusted Git executable."""

import os
from dataclasses import dataclass, field
from pathlib import Path

from delivery_assurance.platform.documents import GateError
from delivery_assurance.platform.process import (
    UNLIMITED,
    Deadline,
    OutputTooLargeError,
    ProcessRequest,
    read_bounded,
    run_process,
)

DIFF_OUTPUT_LIMIT_BYTES = 64 * 1024 * 1024
TOPLEVEL_OUTPUT_LIMIT_BYTES = 64 * 1024
FILE_OUTPUT_LIMIT_BYTES = 16 * 1024 * 1024


def checkout_root(path: Path) -> Path | None:
    """Return the nearest directory at or above ``path`` that holds ``.git``, without running Git."""
    for directory in (path.resolve(), *path.resolve().parents):
        if (directory / ".git").exists():
            return directory
    return None


@dataclass(frozen=True)
class GitCli:
    """Source control for the systems gate. Output is logged under the caller's run directory."""

    timeout_seconds: int
    deadline: Deadline = field(default=UNLIMITED, compare=False)
    executable: str = "git"

    def _output(self, workspace: Path, log: Path, limit: int, *command: str) -> bytes:
        errors = log.with_suffix(".stderr.log")
        outcome = run_process(
            ProcessRequest(
                (self.executable, "-C", str(workspace), *command),
                workspace,
                log,
                self.timeout_seconds,
                stderr_log=errors,
            ),
            self.deadline,
        )
        if not outcome.succeeded:
            detail = ""
            if outcome.exit_code is not None:
                try:
                    detail = os.fsdecode(read_bounded(errors, 4096)).strip()
                except (OSError, OutputTooLargeError):
                    detail = ""
            reason = "" if outcome.exit_code is not None else f", {outcome.describe('git')}"
            raise GateError(
                f"could not run git {command[0]} in {str(workspace)!r}"
                + (f" ({detail})" if detail else "")
                + reason
            )
        try:
            return read_bounded(log, limit)
        except OutputTooLargeError as error:
            raise GateError(f"git {command[0]} output is too large: {error}") from None

    def changed_paths(self, repo: Path, base: str, candidate: str, log_dir: Path) -> list[str]:
        paths = self._output(
            repo,
            log_dir / "git-diff.log",
            DIFF_OUTPUT_LIMIT_BYTES,
            "diff",
            "--name-only",
            "-z",
            "--no-renames",
            "--no-relative",
            "--no-ext-diff",
            "--no-textconv",
            "--ignore-submodules=none",
            f"{base}^{{commit}}",
            f"{candidate}^{{commit}}",
            "--",
        )
        return [os.fsdecode(path) for path in paths.split(b"\0") if path]

    def toplevel(self, workspace: Path, log_dir: Path) -> Path:
        root = self._output(
            workspace,
            log_dir / "git-toplevel.log",
            TOPLEVEL_OUTPUT_LIMIT_BYTES,
            "rev-parse",
            "--show-toplevel",
        )
        return Path(os.fsdecode(root.rstrip(b"\n"))).resolve()

    def file_at(self, repo: Path, commit: str, path: str, log_dir: Path) -> bytes | None:
        """Return a file's bytes at ``commit``, or None when the commit has no such file."""
        listed = self._output(
            repo,
            log_dir / "git-ls-tree.log",
            TOPLEVEL_OUTPUT_LIMIT_BYTES,
            "ls-tree",
            "--name-only",
            "-z",
            f"{commit}^{{commit}}",
            "--",
            path,
        )
        if not listed.strip(b"\0"):
            return None
        return self._output(
            repo, log_dir / "git-show.log", FILE_OUTPUT_LIMIT_BYTES, "show", f"{commit}:{path}"
        )

    def head_commit(self, workspace: Path, log_dir: Path) -> str:
        """Return the full ID of the checkout's HEAD commit; fail when it has none."""
        head = self._output(
            workspace,
            log_dir / "git-head.log",
            TOPLEVEL_OUTPUT_LIMIT_BYTES,
            "rev-parse",
            "--verify",
            "--quiet",
            "HEAD^{commit}",
        )
        return os.fsdecode(head.strip())

    def uncommitted_paths(self, workspace: Path, log_dir: Path) -> list[str]:
        """Return repository-relative paths under ``workspace`` that differ from HEAD."""
        status = self._output(
            workspace,
            log_dir / "git-status.log",
            DIFF_OUTPUT_LIMIT_BYTES,
            "status",
            "--porcelain=v1",
            "-z",
            "--no-renames",
            "--untracked-files=all",
            "--ignore-submodules=none",
            "--",
            ".",
        )
        return [os.fsdecode(entry[3:]) for entry in status.split(b"\0") if entry]
