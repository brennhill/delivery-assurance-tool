"""Prepare a disposable copy of a checkout with a fault patch applied by Git."""

import shutil
from dataclasses import dataclass, field
from pathlib import Path

from delivery_assurance.platform.process import UNLIMITED, Deadline, ProcessRequest, run_process

IGNORED = shutil.ignore_patterns(".git", "__pycache__", ".pytest_cache", ".venv", "node_modules")
APPLY_TIMEOUT_SECONDS = 60


@dataclass(frozen=True)
class GitPatchWorkspace:
    """Copy the checkout without VCS or cache directories, then ``git apply`` the patch."""

    deadline: Deadline = field(default=UNLIMITED, compare=False)
    executable: str = "git"

    def prepare(self, source: Path, destination: Path, patch: Path | None, log: Path) -> str | None:
        shutil.copytree(source, destination, ignore=IGNORED, symlinks=True)
        if patch is None:
            log.write_text("fixture fault: no patch applied\n")
            return None
        if not patch.is_file():
            return f"fault patch {patch} does not exist"
        outcome = run_process(
            ProcessRequest(
                (self.executable, "apply", "--whitespace=nowarn", str(patch.resolve())),
                destination,
                log,
                APPLY_TIMEOUT_SECONDS,
            ),
            self.deadline,
        )
        if outcome.succeeded:
            return None
        if outcome.exit_code is not None:
            return "the fault patch no longer applies, update it for the current source"
        return outcome.describe("git apply")
