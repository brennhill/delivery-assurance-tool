"""Produce candidate-bound pytest evidence from a protected test harness."""

import hashlib
import json
import tempfile
from collections import defaultdict
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Protocol

from delivery_assurance.evidence.test_run.test_run_domain import (
    OUTCOMES,
    RunOutcome,
    combine_runs,
    run_directory_name,
)
from delivery_assurance.gating.policy.policy_domain import (
    MAX_RUNS,
    EvaluationRequirement,
    load_runs,
    required_evaluations,
    valid_run_count,
)
from delivery_assurance.platform.digests import file_digest, input_digest
from delivery_assurance.platform.documents import (
    FINGERPRINT,
    GateError,
    matches,
    parse_json,
    publish_text,
    read_json,
)
from delivery_assurance.platform.process import UNLIMITED, Deadline
from delivery_assurance.traceability.criterion.criterion_service import (
    EVAL_PREFIX,
    Config,
    ConfigurationError,
    Report,
    TestSelection,
    criterion_fingerprint,
    item_name,
    scan,
    select_test,
)

MAX_RECORD_BYTES = 64 * 1024
harness_digest = input_digest
"""Fingerprint the approved harness closure; the same algorithm as ``inputs.input_digest``."""

EVIDENCE_DIR = "DELIVERY_ASSURANCE_PYTEST_EVIDENCE_DIR"


def read_snapshot(path: Path, label: str) -> tuple[object, str]:
    with path.open("rb") as stream:
        raw = stream.read(MAX_RECORD_BYTES + 1)
    if len(raw) > MAX_RECORD_BYTES:
        raise GateError(f"{label} exceeds {MAX_RECORD_BYTES} bytes")
    try:
        data: object = parse_json(raw.decode("utf-8"))
    except (ValueError, RecursionError) as error:
        raise GateError(f"invalid {label} JSON: {path}") from error
    return data, "sha256:" + hashlib.sha256(raw).hexdigest()


def _digest(value: object, label: str) -> str:
    if not isinstance(value, str) or not matches(FINGERPRINT, value):
        raise GateError(f"runner specification {label} must be a SHA-256 digest")
    return value


def _harness_inputs(inputs: object) -> tuple[str, ...]:
    if (
        not isinstance(inputs, list)
        or not inputs
        or not all(isinstance(v, str) and v for v in inputs)
    ):
        raise GateError("runner specification requires a nonempty harness input list")
    return tuple(inputs)


@dataclass(frozen=True)
class Runner:
    python: Path
    config: Path
    version: str
    python_digest: str
    configuration_digest: str
    specification_digest: str
    toolchain_digest: str
    harness_digest: str
    harness_inputs: tuple[str, ...]

    @classmethod
    def load(cls, spec: Path) -> "Runner":
        data, spec_digest = read_snapshot(spec, "protected runner specification")
        fields = {
            "python",
            "config",
            "pytest_version",
            "python_digest",
            "configuration_digest",
            "toolchain_digest",
            "harness_digest",
            "harness_inputs",
        }
        if not isinstance(data, dict) or data.keys() != fields:
            raise GateError("invalid protected runner specification")
        if not all(
            isinstance(data[key], str) and data[key].strip() for key in fields - {"harness_inputs"}
        ):
            raise GateError("runner specification fields must be nonempty strings")
        inputs = _harness_inputs(data["harness_inputs"])
        runner = cls(
            (spec.parent / data["python"]).absolute(),
            (spec.parent / data["config"]).resolve(),
            data["pytest_version"],
            data["python_digest"],
            data["configuration_digest"],
            spec_digest,
            _digest(data["toolchain_digest"], "toolchain_digest"),
            _digest(data["harness_digest"], "harness_digest"),
            inputs,
        )
        if file_digest(runner.python) != runner.python_digest:
            raise GateError("runner Python digest differs from the protected specification")
        if file_digest(runner.config) != runner.configuration_digest:
            raise GateError("pytest configuration differs from the protected specification")
        return runner


@dataclass(frozen=True)
class EvidenceRun:
    root: Path
    selection: TestSelection
    artifact: Path
    candidate: str
    environment: str
    output: Path
    timeout_seconds: int
    provenance: Path | None
    criteria: Config | None = None
    extra_env: tuple[tuple[str, str], ...] = ()
    """Fixture environment settings, used to run a check under a declared fault."""
    runs: int = 1
    """Consecutive runs of the selected test; every run must agree for a pass or a fail."""
    obligation_fingerprint: str | None = None
    """Set for a version 2 obligation: ``selection.criterion`` then holds its evaluation ID."""


def verify_harness(run: EvidenceRun, runner: Runner, test: Path, *, after: bool = False) -> None:
    inputs = tuple((run.root / name).resolve() for name in runner.harness_inputs)
    required = [test]
    directory = test.parent
    while directory.is_relative_to(run.root):
        conftest = directory / "conftest.py"
        if conftest.is_file():
            required.append(conftest)
        directory = directory.parent
    for path in required:
        if not any(path.resolve().is_relative_to(approved) for approved in inputs):
            raise GateError(f"pytest harness input is outside the approved inputs: {path}")
    if input_digest(run.root, runner.harness_inputs) != runner.harness_digest:
        reason = "changed during verification" if after else "differs from the approved digest"
        raise GateError(f"pytest harness {reason}")


def check_candidate(run: EvidenceRun) -> str:
    return candidate_artifact(run.artifact, run.candidate, run.provenance)


def candidate_artifact(artifact_path: Path, candidate: str, provenance: Path | None) -> str:
    """Return the artifact digest once it is bound to ``candidate``.

    Without a build receipt the candidate must be the artifact's own digest; with one, the
    protected receipt must name exactly this source candidate and artifact digest.
    """
    artifact = file_digest(artifact_path)
    if provenance is None:
        if not matches(FINGERPRINT, candidate) or candidate != artifact:
            raise GateError("artifact digest differs from the expected candidate")
    else:
        build = read_json(provenance, "protected build provenance", max_bytes=MAX_RECORD_BYTES)
        if build != {"source": candidate, "artifact": artifact}:
            raise GateError("protected build provenance does not match the candidate and artifact")
    return artifact


def run_directory(evidence_dir: Path, ident: str, kind: str = "pytest") -> Path:
    """Return the producer run directory holding ``ident``'s evidence.

    ``evidence_dir`` may name one producer run, or the ``--output`` parent of several runs so
    that one gate run can verify several evaluations. A parent must hold exactly one run for
    each evaluation, so an older run can never be picked over a newer one. ``kind`` names the
    producer in diagnostics.
    """
    if (evidence_dir / f"{ident}.json").is_file():
        return evidence_dir
    runs = sorted(path.parent for path in evidence_dir.glob(f"*/{ident}.json"))
    if len(runs) > 1:
        raise GateError(f"{evidence_dir} holds {len(runs)} {kind} runs for {ident}")
    if not runs:
        raise GateError(f"{evidence_dir} holds no {kind} evidence for {ident}")
    return runs[0]


@dataclass(frozen=True)
class PytestResult:
    outcome: str
    detail: str | None = None
    observation_digest: str | None = None


def observe_test(report: Path, test: str) -> PytestResult:
    observed, digest = read_snapshot(report, "pytest observation")
    if not isinstance(observed, dict) or observed.get("test") != test:
        raise GateError("pytest observation does not identify the selected test")
    outcome = observed.get("outcome")
    if outcome not in OUTCOMES:
        raise GateError("pytest observation has an invalid outcome")
    detail = observed.get("detail")
    return PytestResult(str(outcome), detail if isinstance(detail, str) else None, digest)


class TestRunner(Protocol):
    def __call__(self, run: EvidenceRun, runner: Runner, directory: Path) -> PytestResult:
        """Run the selected test in ``directory`` and return its observed outcome."""
        ...


@dataclass(frozen=True)
class _Evaluation:
    ident: str
    fingerprint: str
    property_digest: str | None
    test_file: Path


def _resolve(run: EvidenceRun, report: Report | None) -> _Evaluation:
    """Identify the evaluation, its fingerprint and the test file that the selection names."""
    if run.obligation_fingerprint is not None:
        path, separator, _ = run.selection.test.partition("::")
        test_file = run.root / path
        if not separator or not test_file.is_file():
            raise GateError(
                f"{run.selection.criterion} names no pytest test file: {run.selection.test!r}"
            )
        return _Evaluation(run.selection.criterion, run.obligation_fingerprint, None, test_file)
    config = run.criteria or Config(root=run.root)
    selected = select_test(report or scan(config), run.selection)
    criterion = selected.criteria[run.selection.criterion]
    return _Evaluation(
        item_name(EVAL_PREFIX, criterion.id),
        criterion_fingerprint(run.root, criterion, selected.links),
        criterion.digest,
        run.root / selected.links[0].path,
    )


def _run_entry(observation: PytestResult, directory: Path) -> dict[str, object]:
    return {
        "outcome": observation.outcome,
        "detail": observation.detail,
        "log_digest": file_digest(directory / "pytest.log"),
        "observation_digest": observation.observation_digest,
    }


def produce(
    run: EvidenceRun, runner: Runner, run_test: TestRunner, report: Report | None = None
) -> Path:
    """Run the selected test ``run.runs`` times and publish one evidence record for all runs.

    Pass the criteria ``report`` already scanned from this checkout to avoid a second scan.
    """
    if not valid_run_count(run.runs):
        raise GateError(f"pytest runs must be an integer from 1 through {MAX_RUNS}")
    artifact = check_candidate(run)
    evaluation = _resolve(run, report)
    verify_harness(run, runner, evaluation.test_file)
    run.output.mkdir(parents=True, exist_ok=True)
    directory = Path(tempfile.mkdtemp(prefix="pytest-", dir=run.output))
    outcomes, runs = [], []
    for number in range(1, run.runs + 1):
        run_dir = directory / run_directory_name(number, run.runs)
        run_dir.mkdir(exist_ok=True)
        observation = run_test(run, runner, run_dir)
        verify_harness(run, runner, evaluation.test_file, after=True)
        outcomes.append(RunOutcome(observation.outcome, observation.detail))
        runs.append(_run_entry(observation, run_dir))
    if file_digest(runner.config) != runner.configuration_digest:
        raise GateError("pytest configuration changed during verification")
    if file_digest(run.artifact) != artifact:
        raise GateError("release artifact changed during verification")
    combined = combine_runs(outcomes)
    record = {
        "id": evaluation.ident,
        "candidate": run.candidate,
        "environment": run.environment,
        "fingerprint": evaluation.fingerprint,
        "outcome": combined.outcome,
        "detail": combined.detail,
        "artifact": artifact,
        "verification": {"kind": "test", "test": run.selection.test},
        "property_digest": evaluation.property_digest,
        "configuration_digest": runner.configuration_digest,
        "runner_digest": runner.specification_digest,
        "harness_digest": runner.harness_digest,
        "toolchain": {
            "python_digest": runner.python_digest,
            "pytest_version": runner.version,
            "digest": runner.toolchain_digest,
        },
        "run_count": run.runs,
        "runs": runs,
    }
    publish_text(directory / f"{evaluation.ident}.json", json.dumps(record, indent=2))
    return directory


@dataclass(frozen=True)
class PytestEvaluation:
    """One required evaluation of a decision, and the pytest selection that verifies it."""

    ident: str
    selection: TestSelection | None
    runs: int = 1
    obligation_fingerprint: str | None = None
    problem: str | None = None
    """Why no single pytest node can be selected; set exactly when ``selection`` is None."""


class _GeneratedEvaluations:
    """Map generated ``CRITEVAL-*`` evaluation IDs back to their criteria and linked tests."""

    def __init__(self, report: Report, root: Path) -> None:
        self.report = report
        self.root = root
        self.criteria: dict[str, list[str]] = defaultdict(list)
        for ident in sorted(report.criteria):
            self.criteria[item_name(EVAL_PREFIX, ident)].append(ident)

    def select(self, ident: str, fingerprint: str) -> TestSelection | str:
        """Return the selection for ``ident``, or why no single pytest test can be chosen."""
        criteria = self.criteria.get(ident, [])
        if len(criteria) != 1:
            return f"{len(criteria)} criteria generate this evaluation"
        return _criterion_selection(self.report, self.root, criteria[0], fingerprint)


def _criterion_selection(
    report: Report, root: Path, criterion_id: str, fingerprint: str
) -> TestSelection | str:
    """Select the criterion's one linked pytest test, or explain why none can be chosen.

    A criterion linked to several tests is resolved by the one test whose generated fingerprint
    is the policy's, as ``criteria --from-test`` registered it.
    """
    criterion = report.criteria[criterion_id]
    if criterion.pending is not None or criterion.decision is not None:
        return f"criterion {criterion_id} is not active"
    tests = sorted({link.test for link in report.tests_for(criterion_id) if "::" in link.test})
    candidates = []
    for test in tests:
        selection = TestSelection(criterion_id, test)
        try:
            selected = select_test(report, selection)
        except ConfigurationError as error:
            return str(error)
        candidates.append((selection, criterion_fingerprint(root, criterion, selected.links)))
    if len(candidates) > 1:
        candidates = [item for item in candidates if item[1] == fingerprint]
    if len(candidates) != 1:
        return (
            f"criterion {criterion_id} links {len(tests)} pytest tests and {len(candidates)} "
            "match the policy fingerprint, select one with --criterion and --test"
        )
    return candidates[0][0]


def _plan_entry(
    ident: str, requirement: EvaluationRequirement, generated: _GeneratedEvaluations, runs: int
) -> PytestEvaluation | None:
    scope = requirement.verification
    if isinstance(scope, dict) and scope.get("kind") == "test":
        selection = TestSelection(ident, str(scope["test"]))
        return PytestEvaluation(ident, selection, runs, requirement.fingerprint)
    if not ident.startswith(f"{EVAL_PREFIX}-"):
        return None
    if requirement.property_ref is not None:
        return PytestEvaluation(
            ident, None, runs, problem="version 2 obligation declares no test verification"
        )
    chosen = generated.select(ident, requirement.fingerprint)
    if isinstance(chosen, str):
        return PytestEvaluation(ident, None, runs, problem=chosen)
    return PytestEvaluation(ident, chosen, runs)


def plan_pytest_evaluations(
    policy: Path, decision: str, report: Report, root: Path
) -> list[PytestEvaluation]:
    """Return every required evaluation of ``decision`` that pytest verifies, in ID order.

    Version 2 obligations with a ``test`` verification and generated ``CRITEVAL-*`` entries are
    pytest evaluations. Other evaluations belong to other validators and are left out.
    """
    required = required_evaluations(policy, decision)
    runs = load_runs(policy)
    generated = _GeneratedEvaluations(report, root)
    planned = (
        _plan_entry(ident, requirement, generated, runs.get(ident, 1))
        for ident, requirement in sorted(required.items())
    )
    return [entry for entry in planned if entry is not None]


@dataclass(frozen=True)
class DecisionEvidence:
    directories: list[Path]
    problems: list[tuple[str, str]]
    """Evaluation ID and reason for each selected evaluation that produced no evidence."""


def produce_decision(
    run: EvidenceRun, policy: Path, decision: str, runner: Runner, run_test: TestRunner
) -> DecisionEvidence:
    """Produce one evidence run per pytest evaluation that ``decision`` requires.

    ``run`` supplies the shared candidate, artifact, environment, output and limits; its own
    selection and run count are replaced by each evaluation's. A failure for one evaluation is
    reported, and the remaining evaluations are still produced.
    """
    check_candidate(run)
    report = scan(run.criteria or Config(root=run.root))
    planned = plan_pytest_evaluations(policy, decision, report, run.root)
    if not planned:
        raise GateError(f"decision {decision!r} requires no pytest evaluation")
    directories, problems = [], []
    for entry in planned:
        if entry.selection is None:
            problems.append((entry.ident, entry.problem or "no pytest selection"))
            continue
        evaluation_run = replace(
            run,
            selection=entry.selection,
            runs=entry.runs,
            obligation_fingerprint=entry.obligation_fingerprint,
        )
        try:
            directories.append(produce(evaluation_run, runner, run_test, report))
        except (GateError, ConfigurationError, OSError) as error:
            problems.append((entry.ident, str(error)))
    return DecisionEvidence(directories, problems)


def pytest_worker_runner(deadline: Deadline = UNLIMITED) -> TestRunner:
    """Return the runner that executes one test in the isolated pytest worker."""
    from delivery_assurance.evidence.test_run.gateways.pytest_runner import (  # noqa: PLC0415
        PytestWorkerRunner,
    )

    return PytestWorkerRunner(deadline)


class InterpreterProbe(Protocol):
    def pytest_version(self, python: Path) -> str:
        """Return the pytest version installed for ``python``."""
        ...

    def toolchain_digest(self, python: Path) -> str:
        """Return the worker's toolchain fingerprint computed inside ``python``."""
        ...


def interpreter_probe(deadline: Deadline = UNLIMITED) -> InterpreterProbe:
    """Return the probe that asks a protected interpreter for its pytest version."""
    from delivery_assurance.evidence.test_run.gateways.pytest_runner import (  # noqa: PLC0415
        InterpreterProbeCli,
    )

    return InterpreterProbeCli(deadline)


@dataclass(frozen=True)
class RunnerInit:
    root: Path
    spec: Path
    python: Path
    config: Path
    harness_inputs: tuple[str, ...]


def _spec_path(path: Path, spec_dir: Path) -> str:
    """Store a path relative to the spec when it lives below the spec's directory."""
    absolute = path.absolute()
    if absolute.is_relative_to(spec_dir):
        return absolute.relative_to(spec_dir).as_posix()
    return str(absolute)


def initialize_runner(request: RunnerInit, probe: InterpreterProbe) -> str:
    """Write a runner specification for the approved environment and return its digest.

    Every digest is computed from the files as they are now, so run this only in the approved
    environment and on the approved checkout, then review and protect the written file.
    """
    if request.spec.exists():
        raise GateError(f"refusing to overwrite {request.spec}; remove it to regenerate")
    if not request.harness_inputs:
        raise GateError("declare at least one harness input")
    spec_dir = request.spec.parent.absolute()
    specification = {
        "python": _spec_path(request.python, spec_dir),
        "python_digest": file_digest(request.python),
        "config": _spec_path(request.config, spec_dir),
        "configuration_digest": file_digest(request.config),
        "pytest_version": probe.pytest_version(request.python),
        "toolchain_digest": _digest(probe.toolchain_digest(request.python), "toolchain_digest"),
        "harness_inputs": list(request.harness_inputs),
        "harness_digest": input_digest(request.root, request.harness_inputs),
    }
    spec_dir.mkdir(parents=True, exist_ok=True)
    publish_text(request.spec, json.dumps(specification, indent=2) + "\n")
    Runner.load(request.spec)
    return file_digest(request.spec)


@dataclass(frozen=True)
class HarnessReview:
    """Whether a test file is an approved harness input and whether the harness drifted."""

    is_input: bool
    is_changed: bool


def review_harness(spec: Path, root: Path, test: str) -> HarnessReview:
    """Compare ``root``'s harness with the runner specification's approved digest.

    Only the harness fields are read, so this works outside the approved interpreter. A changed
    digest means the runner must be re-approved with ``pytest-evidence init``.
    """
    data, _ = read_snapshot(spec, "protected runner specification")
    if not isinstance(data, dict):
        raise GateError("invalid protected runner specification")
    inputs = _harness_inputs(data.get("harness_inputs"))
    approved = _digest(data.get("harness_digest"), "harness_digest")
    path = (root / test).resolve()
    is_input = any(path.is_relative_to((root / name).resolve()) for name in inputs)
    return HarnessReview(is_input, input_digest(root, inputs) != approved)
