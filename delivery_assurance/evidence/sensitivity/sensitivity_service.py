"""Run a required check under each declared fault and publish sensitivity receipts.

A fault is a source patch applied to a disposable copy of the approved checkout, or a fixture
environment setting. A fault counts as detected only when the check completes with an assertion
failure; a pass means the check missed it, and anything else is incomplete.
"""

import json
import tempfile
from dataclasses import dataclass
from pathlib import Path
from typing import Protocol

from delivery_assurance.evidence.sensitivity.gateways.fault_workspace import GitPatchWorkspace
from delivery_assurance.evidence.sensitivity.sensitivity_domain import DETECTED
from delivery_assurance.evidence.test_run.test_run_service import (
    EvidenceRun,
    PytestResult,
    Runner,
    TestRunner,
)
from delivery_assurance.gating.policy.policy_domain import (
    Fault,
    fault_digest,
    load_sensitivity,
    required_evaluations,
)
from delivery_assurance.platform.digests import file_digest, input_digest
from delivery_assurance.platform.documents import GateError, publish_text
from delivery_assurance.platform.process import Deadline
from delivery_assurance.traceability.criterion.criterion_service import TestSelection


class FaultWorkspace(Protocol):
    def prepare(self, source: Path, destination: Path, patch: Path | None, log: Path) -> str | None:
        """Copy ``source`` to ``destination`` and apply ``patch``; return why it failed, if so."""
        ...


def git_patch_workspace(deadline: Deadline) -> FaultWorkspace:
    """Return fault workspaces made by copying the checkout and applying a patch with ``git apply``."""
    return GitPatchWorkspace(deadline)


@dataclass(frozen=True)
class SensitivityRun:
    root: Path
    policy: Path
    decision: str
    evaluation: str
    test: str
    artifact: Path
    output: Path
    timeout_seconds: int


def _outcome(result: PytestResult) -> tuple[str, str | None]:
    if result.outcome == "fail":
        return DETECTED, None
    if result.outcome == "pass":
        return "undetected", "the check passed with the fault in place"
    return "incomplete", result.detail or f"the check was {result.outcome} under the fault"


def _run_fault(  # noqa: PLR0913, PLR0917
    run: SensitivityRun,
    fault: Fault,
    runner: Runner,
    workspace: FaultWorkspace,
    run_test: TestRunner,
    directory: Path,
) -> tuple[str, str | None]:
    patch = run.policy.parent / fault.patch if fault.patch is not None else None
    with tempfile.TemporaryDirectory(prefix="fault-") as temporary:
        copy = Path(temporary) / "checkout"
        reason = workspace.prepare(run.root, copy, patch, directory / "apply.log")
        if reason is not None:
            return "incomplete", reason
        if input_digest(copy, runner.harness_inputs) != runner.harness_digest:
            return "incomplete", "the fault changes the approved test harness"
        evidence_run = EvidenceRun(
            copy,
            TestSelection(run.evaluation, run.test),
            run.artifact,
            "",
            "",
            directory,
            run.timeout_seconds,
            None,
            extra_env=fault.env,
        )
        return _outcome(run_test(evidence_run, runner, directory))


def produce_receipts(
    run: SensitivityRun, runner: Runner, workspace: FaultWorkspace, run_test: TestRunner
) -> tuple[Path, dict[str, str]]:
    """Run every declared fault, publish one receipt per fault, and return each outcome."""
    requirement = required_evaluations(run.policy, run.decision).get(run.evaluation)
    if requirement is None:
        raise GateError(f"{run.decision} does not require {run.evaluation!r}")
    sensitivity = load_sensitivity(run.policy).get(run.evaluation)
    if sensitivity is None:
        raise GateError(f"the policy declares no sensitivity faults for {run.evaluation!r}")
    scope = requirement.verification
    if isinstance(scope, dict) and scope.get("kind") == "test" and scope.get("test") != run.test:
        raise GateError(f"{run.evaluation} is verified by {scope.get('test')!r}, not {run.test!r}")
    test_file = (run.root / run.test.partition("::")[0]).resolve()
    if not any(
        test_file.is_relative_to((run.root / name).resolve()) for name in runner.harness_inputs
    ):
        raise GateError(f"test {run.test!r} is outside the approved harness inputs")
    if input_digest(run.root, runner.harness_inputs) != runner.harness_digest:
        raise GateError("pytest harness differs from the approved digest")
    baseline = run.output / run.evaluation / ".baseline"
    baseline.mkdir(parents=True, exist_ok=True)
    outcome, detail = _run_fault(run, Fault("baseline"), runner, workspace, run_test, baseline)
    if outcome != "undetected":
        observed = "it failed" if outcome == DETECTED else (detail or "it did not complete")
        raise GateError(f"{run.test} must pass without a fault first: {observed}")
    target = run.output / run.evaluation
    outcomes = {}
    for fault in sensitivity.faults:
        directory = target / fault.id
        directory.mkdir(parents=True, exist_ok=True)
        (directory / "pytest.log").write_bytes(b"")
        outcome, detail = _run_fault(run, fault, runner, workspace, run_test, directory)
        receipt = {
            "evaluation": run.evaluation,
            "fault": fault.id,
            "fingerprint": requirement.fingerprint,
            "fault_digest": fault_digest(fault, run.policy.parent),
            "test": run.test,
            "outcome": outcome,
            "detail": detail,
            "log_digest": file_digest(directory / "pytest.log"),
        }
        publish_text(target / f"{fault.id}.json", json.dumps(receipt, indent=2) + "\n")
        outcomes[fault.id] = outcome
    return target, outcomes
