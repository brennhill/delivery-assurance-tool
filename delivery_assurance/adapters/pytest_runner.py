"""Launch the protected pytest worker for one selected test node."""

import os
from dataclasses import dataclass, field
from pathlib import Path

from delivery_assurance.adapters.process import (
    UNLIMITED,
    Deadline,
    ProcessRequest,
    ProcessStatus,
    run_process,
)
from delivery_assurance.pytest_evidence import EvidenceRun, PytestResult, Runner, observe_test

WORKER_MODULE = "delivery_assurance.adapters.pytest_worker"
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
