"""Run a required check under each declared fault and publish sensitivity receipts.

A fault is a source patch applied to a disposable copy of the approved checkout, a fixture
environment setting, or a generated mutant written over one file of the copy. A fault counts as
detected only when the check completes with an assertion failure; a pass means the check missed
it, and anything else is incomplete.
"""

import json
import tempfile
from dataclasses import dataclass
from pathlib import Path
from typing import Protocol

from delivery_assurance.evidence.mutation.mutation_domain import Mutant
from delivery_assurance.evidence.sensitivity.gateways.fault_workspace import GitPatchWorkspace
from delivery_assurance.evidence.sensitivity.sensitivity_domain import (
    DETECTED,
    GENERATED,
    GENERATED_DIR,
    INCOMPLETE_OUTCOME,
    UNDETECTED,
    generated_verdict,
    patched_file_digests,
    read_patch,
    receipt_file,
    regenerate,
)
from delivery_assurance.evidence.test_run.test_run_service import (
    EvidenceRun,
    PytestResult,
    Runner,
    TestRunner,
)
from delivery_assurance.gating.policy.policy_domain import (
    EvaluationRequirement,
    Fault,
    Generate,
    Sensitivity,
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
    generate: bool = False
    """Also run the mutants generated from the policy's ``generate`` entry."""


@dataclass(frozen=True)
class FaultOutcome:
    outcome: str
    detail: str | None = None


@dataclass(frozen=True)
class _Harness:
    """Everything a fault run needs besides the fault itself."""

    run: SensitivityRun
    runner: Runner
    workspace: FaultWorkspace
    run_test: TestRunner
    requirement: EvaluationRequirement


def _outcome(result: PytestResult) -> FaultOutcome:
    if result.outcome == "fail":
        return FaultOutcome(DETECTED)
    if result.outcome == "pass":
        return FaultOutcome(UNDETECTED, "the check passed with the fault in place")
    return FaultOutcome(
        INCOMPLETE_OUTCOME, result.detail or f"the check was {result.outcome} under the fault"
    )


def _write_mutant(copy: Path, mutant: Mutant, log: Path) -> str | None:
    target = copy / mutant.path
    if not target.resolve().is_relative_to(copy.resolve()) or not target.is_file():
        return f"mutant target {mutant.path} is missing from the checkout copy"
    target.write_text(mutant.source, encoding="utf-8")
    with log.open("a", encoding="utf-8") as stream:
        stream.write(f"mutant {mutant.id}: {mutant.label} -> {mutant.replacement}\n")
    return None


def _run_case(
    harness: _Harness, directory: Path, fault: Fault, mutant: Mutant | None = None
) -> FaultOutcome:
    run = harness.run
    patch = run.policy.parent / fault.patch if fault.patch is not None else None
    with tempfile.TemporaryDirectory(prefix="fault-") as temporary:
        copy = Path(temporary) / "checkout"
        log = directory / "apply.log"
        reason = harness.workspace.prepare(run.root, copy, patch, log)
        if reason is None and mutant is not None:
            reason = _write_mutant(copy, mutant, log)
        if reason is not None:
            return FaultOutcome(INCOMPLETE_OUTCOME, reason)
        if input_digest(copy, harness.runner.harness_inputs) != harness.runner.harness_digest:
            return FaultOutcome(INCOMPLETE_OUTCOME, "the fault changes the approved test harness")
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
        return _outcome(harness.run_test(evidence_run, harness.runner, directory))


def _case_directory(directory: Path) -> Path:
    directory.mkdir(parents=True, exist_ok=True)
    (directory / "pytest.log").write_bytes(b"")
    return directory


def _identity(harness: _Harness) -> dict[str, object]:
    return {
        "evaluation": harness.run.evaluation,
        "fingerprint": harness.requirement.fingerprint,
        "test": harness.run.test,
    }


def _run_fault(harness: _Harness, fault: Fault, target: Path) -> FaultOutcome:
    """Run one declared fault and publish its receipt."""
    policy_dir = harness.run.policy.parent
    directory = _case_directory(target / fault.id)
    patched: dict[str, str] | None = None
    try:
        if fault.patch is not None:
            patched = patched_file_digests(harness.run.root, read_patch(policy_dir, fault))
    except GateError as error:
        result = FaultOutcome(INCOMPLETE_OUTCOME, str(error))
    else:
        result = _run_case(harness, directory, fault)
    receipt = {
        **_identity(harness),
        "fault": fault.id,
        "fault_digest": fault_digest(fault, policy_dir),
        "outcome": result.outcome,
        "detail": result.detail,
        "log_digest": file_digest(directory / "pytest.log"),
    }
    if patched is not None:
        receipt["patched_files"] = patched
    publish_text(receipt_file(harness.run.output, harness.run.evaluation, fault.id), _json(receipt))
    return result


def _json(value: object) -> str:
    return json.dumps(value, indent=2) + "\n"


def _run_mutant(harness: _Harness, mutant: Mutant, logs: Path) -> dict[str, object]:
    """Run the check under one mutant, publish its receipt, and return its summary entry."""
    directory = _case_directory(logs / mutant.id)
    result = _run_case(harness, directory, Fault(mutant.id), mutant)
    entry: dict[str, object] = {
        "label": mutant.label,
        "outcome": result.outcome,
        "log_digest": file_digest(directory / "pytest.log"),
    }
    receipt = {
        **_identity(harness),
        "mutant": mutant.id,
        "path": mutant.path,
        "line": mutant.line,
        "column": mutant.column,
        "operator": mutant.operator,
        "replacement": mutant.replacement,
        "detail": result.detail,
        **entry,
    }
    publish_text(logs / f"{mutant.id}.json", _json(receipt))
    return entry


def _run_generated(harness: _Harness, generate: Generate, target: Path) -> FaultOutcome:
    """Run every generated mutant and publish one receipt each plus the summary receipt."""
    logs = target / GENERATED_DIR
    logs.mkdir(parents=True, exist_ok=True)
    summary: dict[str, object] = {
        **_identity(harness),
        "generate": {"paths": list(generate.paths), "max_mutants": generate.max_mutants},
    }
    try:
        summary["patched_files"] = patched_file_digests(harness.run.root, generate.paths)
        mutants = regenerate(harness.run.root, generate)
    except GateError as error:
        result = FaultOutcome(INCOMPLETE_OUTCOME, str(error))
        mutants = ()
    else:
        entries = {mutant.id: _run_mutant(harness, mutant, logs) for mutant in mutants}
        outcomes = {ident: str(entry["outcome"]) for ident, entry in entries.items()}
        result = FaultOutcome(*generated_verdict(mutants, outcomes, generate.min_kill_ratio))
        detected = sum(outcome == DETECTED for outcome in outcomes.values())
        summary |= {
            "mutants": entries,
            "detected": detected,
            "total": len(mutants),
            "kill_ratio": detected / len(mutants) if mutants else 0,
            "min_kill_ratio": float(generate.min_kill_ratio),
            "survivors": [m.label for m in mutants if outcomes[m.id] == UNDETECTED],
        }
    summary |= {"outcome": result.outcome, "detail": result.detail}
    publish_text(
        receipt_file(harness.run.output, harness.run.evaluation, GENERATED), _json(summary)
    )
    return result


def _checked_sensitivity(
    run: SensitivityRun, runner: Runner
) -> tuple[EvaluationRequirement, Sensitivity]:
    """Refuse a run whose evaluation, test or harness the policy and runner do not approve."""
    requirement = required_evaluations(run.policy, run.decision).get(run.evaluation)
    if requirement is None:
        raise GateError(f"{run.decision} does not require {run.evaluation!r}")
    sensitivity = load_sensitivity(run.policy).get(run.evaluation)
    if sensitivity is None:
        raise GateError(f"the policy declares no sensitivity faults for {run.evaluation!r}")
    if run.generate and sensitivity.generate is None:
        raise GateError(f"the policy declares no generate entry for {run.evaluation!r}")
    if not run.generate and not sensitivity.faults:
        raise GateError(
            f"the policy declares only generated faults for {run.evaluation!r}, pass --generate"
        )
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
    return requirement, sensitivity


def produce_receipts(
    run: SensitivityRun, runner: Runner, workspace: FaultWorkspace, run_test: TestRunner
) -> tuple[Path, dict[str, FaultOutcome]]:
    """Run every declared fault, publish one receipt per fault, and return each outcome.

    With ``run.generate``, the generated mutants' verdict is returned under ``GENERATED``.
    """
    requirement, sensitivity = _checked_sensitivity(run, runner)
    harness = _Harness(run, runner, workspace, run_test, requirement)
    target = run.output / run.evaluation
    baseline = _run_case(harness, _case_directory(target / ".baseline"), Fault("baseline"))
    if baseline.outcome != UNDETECTED:
        observed = (
            "it failed"
            if baseline.outcome == DETECTED
            else (baseline.detail or "it did not complete")
        )
        raise GateError(f"{run.test} must pass without a fault first: {observed}")
    outcomes = {fault.id: _run_fault(harness, fault, target) for fault in sensitivity.faults}
    if run.generate and sensitivity.generate is not None:
        outcomes[GENERATED] = _run_generated(harness, sensitivity.generate, target)
    return target, outcomes
