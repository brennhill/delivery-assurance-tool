"""Run external tools with streamed logs, a per-command timeout, and a command-wide deadline."""

import contextlib
import os
import signal
import subprocess
import time
from collections.abc import Mapping
from dataclasses import dataclass
from enum import Enum
from pathlib import Path


class ProcessStatus(Enum):
    EXITED = "exited"
    TIMED_OUT = "timed out"
    DEADLINE = "exceeded the command deadline"
    INTERRUPTED = "was interrupted"
    LAUNCH_FAILED = "could not start"


class Deadline:
    """A monotonic budget shared by every subprocess one command launches."""

    def __init__(self, seconds: float | None) -> None:
        self._end = None if seconds is None else time.monotonic() + seconds

    def remaining_seconds(self) -> float | None:
        return None if self._end is None else max(0.0, self._end - time.monotonic())

    def limit(self, timeout_seconds: float) -> tuple[float, bool]:
        """Return the effective timeout and whether the deadline, not the timeout, bounds it."""
        remaining = self.remaining_seconds()
        if remaining is None or remaining >= timeout_seconds:
            return timeout_seconds, False
        return remaining, True


UNLIMITED = Deadline(None)


@dataclass(frozen=True)
class ProcessRequest:
    command: tuple[str, ...]
    cwd: Path
    log: Path
    timeout_seconds: float
    env: Mapping[str, str] | None = None
    stderr_log: Path | None = None
    """Write stderr separately; by default it is merged into ``log``."""


@dataclass(frozen=True)
class ProcessResult:
    status: ProcessStatus
    exit_code: int | None
    log: Path
    stderr_log: Path | None
    timeout_seconds: float

    @property
    def succeeded(self) -> bool:
        return self.status is ProcessStatus.EXITED and self.exit_code == 0

    def describe(self, name: str) -> str:
        if self.status is ProcessStatus.EXITED:
            return f"{name} exited {self.exit_code}"
        if self.status is ProcessStatus.TIMED_OUT:
            return f"{name} exceeded {self.timeout_seconds:g}s"
        return f"{name} {self.status.value}"


def stop_process(process: "subprocess.Popen[bytes]") -> None:
    """Stop a subprocess and, on POSIX, every process in its session."""
    if os.name == "posix":
        with contextlib.suppress(ProcessLookupError):
            os.killpg(process.pid, signal.SIGKILL)
    else:
        process.kill()
    with contextlib.suppress(subprocess.TimeoutExpired):
        process.wait(timeout=5)


def run_process(request: ProcessRequest, deadline: Deadline = UNLIMITED) -> ProcessResult:
    """Run one command to completion, streaming its output to log files.

    Launch failures, timeouts, an exhausted deadline, and interruption are reported as statuses;
    the child process group is stopped before returning. Callers decide what each status means.
    """
    timeout, bounded_by_deadline = deadline.limit(request.timeout_seconds)

    def result(status: ProcessStatus, code: int | None = None) -> ProcessResult:
        return ProcessResult(status, code, request.log, request.stderr_log, request.timeout_seconds)

    if timeout <= 0:
        request.log.write_bytes(b"")
        return result(ProcessStatus.DEADLINE)
    with contextlib.ExitStack() as stack:
        try:
            output = stack.enter_context(request.log.open("wb"))
            errors = (
                stack.enter_context(request.stderr_log.open("wb"))
                if request.stderr_log is not None
                else subprocess.STDOUT
            )
            # Callers pass argument lists with a trusted, resolved executable and no shell.
            process = subprocess.Popen(  # noqa: S603
                request.command,
                cwd=request.cwd,
                env=None if request.env is None else dict(request.env),
                stdin=subprocess.DEVNULL,
                stdout=output,
                stderr=errors,
                start_new_session=os.name == "posix",
            )
        except OSError:
            return result(ProcessStatus.LAUNCH_FAILED)
        with process:
            try:
                return result(ProcessStatus.EXITED, process.wait(timeout=timeout))
            except subprocess.TimeoutExpired:
                stop_process(process)
                return result(
                    ProcessStatus.DEADLINE if bounded_by_deadline else ProcessStatus.TIMED_OUT
                )
            except KeyboardInterrupt:
                stop_process(process)
                return result(ProcessStatus.INTERRUPTED)
    raise AssertionError("unreachable")  # pragma: no cover


class OutputTooLargeError(ValueError):
    """A captured output exceeded its explicit size limit."""


def read_bounded(path: Path, max_bytes: int) -> bytes:
    """Read a captured output file, refusing anything larger than ``max_bytes``."""
    with path.open("rb") as stream:
        data = stream.read(max_bytes + 1)
    if len(data) > max_bytes:
        raise OutputTooLargeError(f"{path} exceeds {max_bytes} bytes")
    return data
