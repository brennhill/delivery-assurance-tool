"""Launch the protected pytest worker for one selected test node."""

import os
import tempfile
from dataclasses import dataclass, field
from pathlib import Path

from delivery_assurance.evidence.test_run.test_run_service import (
    EvidenceRun,
    PytestResult,
    Runner,
    observe_test,
)
from delivery_assurance.platform.documents import GateError
from delivery_assurance.platform.process import (
    UNLIMITED,
    Deadline,
    OutputTooLargeError,
    ProcessRequest,
    ProcessStatus,
    read_bounded,
    run_process,
)

WORKER_MODULE = "delivery_assurance.evidence.test_run.gateways.pytest_worker"
_OVERRIDDEN = frozenset({"PYTEST_ADDOPTS", "PYTEST_PLUGINS", "PYTEST_DISABLE_PLUGIN_AUTOLOAD"})


@dataclass(frozen=True)
class PytestWorkerRunner:
    """Run the worker in the protected interpreter and read back its observation."""

    deadline: Deadline = field(default=UNLIMITED, compare=False)

    def __call__(self, run: EvidenceRun, runner: Runner, directory: Path) -> PytestResult:
        report = directory / "pytest.json"
        environment = {key: value for key, value in os.environ.items() if key not in _OVERRIDDEN}
        environment["PYTEST_DISABLE_PLUGIN_AUTOLOAD"] = "1"
        environment["DELIVERY_ASSURANCE_TEST_ARTIFACT"] = str(run.artifact)
        environment.update(run.extra_env)
        command = (
            str(runner.python),
            "-I",
            "-B",
            "-X",
            f"pycache_prefix={directory / 'bytecode'}",
            "-m",
            WORKER_MODULE,
            str(report),
            run.selection.test,
            str(runner.config),
            runner.version,
            runner.toolchain_digest,
        )
        log = directory / "pytest.log"
        outcome = run_process(
            ProcessRequest(command, run.root, log, run.timeout_seconds, environment),
            self.deadline,
        )
        if outcome.status is not ProcessStatus.EXITED:
            with log.open("ab") as stream:
                stream.write(
                    f"\npytest execution incomplete: {outcome.describe('pytest')}\n".encode()
                )
            return PytestResult("incomplete", "pytest execution did not complete")
        if outcome.exit_code:
            return PytestResult(
                "incomplete", f"pytest worker exited {outcome.exit_code}, inspect the runner log"
            )
        return observe_test(report, run.selection.test)


PROBE_TIMEOUT_SECONDS = 120
PROBE_OUTPUT_LIMIT_BYTES = 4096


@dataclass(frozen=True)
class InterpreterProbeCli:
    """Ask the approved interpreter for its pytest version and worker toolchain digest."""

    deadline: Deadline = field(default=UNLIMITED, compare=False)

    def _output(self, python: Path, *args: str) -> str:
        with tempfile.TemporaryDirectory(prefix="pytest-probe-") as directory:
            log = Path(directory) / "out.log"
            outcome = run_process(
                ProcessRequest(
                    (str(python), "-I", *args),
                    Path(directory),
                    log,
                    PROBE_TIMEOUT_SECONDS,
                    stderr_log=Path(directory) / "err.log",
                ),
                self.deadline,
            )
            if not outcome.succeeded:
                raise GateError(outcome.describe(f"{python} {' '.join(args)}"))
            try:
                return read_bounded(log, PROBE_OUTPUT_LIMIT_BYTES).decode().strip()
            except (OutputTooLargeError, UnicodeDecodeError) as error:
                raise GateError(f"unexpected output from {python}: {error}") from error

    def pytest_version(self, python: Path) -> str:
        return self._output(python, "-c", "import pytest; print(pytest.__version__)")

    def toolchain_digest(self, python: Path) -> str:
        return self._output(python, "-m", WORKER_MODULE, "--fingerprint")
