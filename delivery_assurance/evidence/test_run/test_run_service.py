"""Produce candidate-bound pytest evidence from a protected test harness."""

import hashlib
import json
import tempfile
from dataclasses import dataclass
from pathlib import Path
from typing import Protocol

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
    if outcome not in ("pass", "fail", "skipped", "incomplete"):
        raise GateError("pytest observation has an invalid outcome")
    detail = observed.get("detail")
    return PytestResult(str(outcome), detail if isinstance(detail, str) else None, digest)


class TestRunner(Protocol):
    def __call__(self, run: EvidenceRun, runner: Runner, directory: Path) -> PytestResult:
        """Run the selected test in ``directory`` and return its observed outcome."""
        ...


def produce(run: EvidenceRun, runner: Runner, run_test: TestRunner) -> Path:
    artifact = check_candidate(run)
    config = run.criteria or Config(root=run.root)
    selected = select_test(scan(config), run.selection)
    criterion = selected.criteria[run.selection.criterion]
    test = run.root / selected.links[0].path
    verify_harness(run, runner, test)
    fingerprint = criterion_fingerprint(run.root, criterion, selected.links)
    ident = item_name(EVAL_PREFIX, criterion.id)
    run.output.mkdir(parents=True, exist_ok=True)
    directory = Path(tempfile.mkdtemp(prefix="pytest-", dir=run.output))
    observation = run_test(run, runner, directory)
    verify_harness(run, runner, test, after=True)
    if file_digest(runner.config) != runner.configuration_digest:
        raise GateError("pytest configuration changed during verification")
    if file_digest(run.artifact) != artifact:
        raise GateError("release artifact changed during verification")
    record = {
        "id": ident,
        "candidate": run.candidate,
        "environment": run.environment,
        "fingerprint": fingerprint,
        "outcome": observation.outcome,
        "detail": observation.detail,
        "artifact": artifact,
        "verification": {"kind": "test", "test": run.selection.test},
        "property_digest": criterion.digest,
        "configuration_digest": runner.configuration_digest,
        "runner_digest": runner.specification_digest,
        "harness_digest": runner.harness_digest,
        "toolchain": {
            "python_digest": runner.python_digest,
            "pytest_version": runner.version,
            "digest": runner.toolchain_digest,
        },
        "log_digest": file_digest(directory / "pytest.log"),
        "observation_digest": observation.observation_digest,
    }
    publish_text(directory / f"{ident}.json", json.dumps(record, indent=2))
    return directory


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
