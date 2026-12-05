"""Produce candidate-bound pytest evidence from a protected test harness."""

import argparse
import hashlib
import json
import os
import subprocess
import sys
import tempfile
from dataclasses import dataclass
from pathlib import Path

from delivery_assurance import (
    FINGERPRINT,
    GateError,
    matches,
    nonblank,
    parse_json,
    positive_int,
    publish_text,
    read_json,
    sha256_digest,
    stop_process,
)
from delivery_assurance_criteria import (
    EVAL_PREFIX,
    Config,
    ConfigurationError,
    TestSelection,
    criteria_config,
    criterion_fingerprint,
    item_name,
    scan,
    select_test,
)

MAX_RECORD_BYTES = 64 * 1024
EVIDENCE_DIR = "DELIVERY_ASSURANCE_PYTEST_EVIDENCE_DIR"


def file_digest(path: Path) -> str:
    with path.open("rb") as stream:
        return "sha256:" + hashlib.file_digest(stream, "sha256").hexdigest()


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
        inputs = data["harness_inputs"]
        if (
            not isinstance(inputs, list)
            or not inputs
            or not all(isinstance(v, str) and v for v in inputs)
        ):
            raise GateError("runner specification requires a nonempty harness input list")
        runner = cls(
            (spec.parent / data["python"]).absolute(),
            (spec.parent / data["config"]).resolve(),
            data["pytest_version"],
            data["python_digest"],
            data["configuration_digest"],
            spec_digest,
            sha256_digest(data["toolchain_digest"]),
            sha256_digest(data["harness_digest"]),
            tuple(inputs),
        )
        if file_digest(runner.python) != runner.python_digest:
            raise GateError("runner Python digest differs from the protected specification")
        if file_digest(runner.config) != runner.configuration_digest:
            raise GateError("pytest configuration differs from the protected specification")
        return runner


def fail_walk(error: OSError) -> None:
    raise error


def harness_digest(root: Path, inputs: tuple[str, ...]) -> str:
    """Fingerprint an approved closure of harness files and directory trees."""
    files: set[Path] = set()
    for name in inputs:
        path = root / name
        if not path.resolve().is_relative_to(root.resolve()) or not path.exists():
            raise GateError(f"invalid harness input {name!r}")
        if path.is_dir():
            for directory, children, names in os.walk(path, onerror=fail_walk):
                for child in children:
                    if (Path(directory) / child).is_symlink():
                        raise GateError(
                            f"harness directory symlink is unsupported: {Path(directory) / child}"
                        )
                children[:] = [
                    child
                    for child in children
                    if child
                    not in {
                        ".git",
                        "__pycache__",
                        ".pytest_cache",
                    }
                ]
                files.update(Path(directory) / file for file in names if not file.endswith(".pyc"))
        else:
            files.add(path)
    digest = hashlib.sha256()
    for path in sorted(files):
        if not path.resolve().is_relative_to(root.resolve()):
            raise GateError(f"harness input escapes its root: {path}")
        if not path.is_file():
            raise GateError(f"harness input is not a regular file: {path}")
        digest.update(json.dumps([str(path.relative_to(root)), file_digest(path)]).encode("utf-8"))
    return "sha256:" + digest.hexdigest()


@dataclass(frozen=True)
class EvidenceRun:
    root: Path
    selection: TestSelection
    artifact: Path
    candidate: str
    environment: str
    output: Path
    timeout: int
    provenance: Path | None
    criteria: Config | None = None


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
    if harness_digest(run.root, runner.harness_inputs) != runner.harness_digest:
        reason = "changed during verification" if after else "differs from the approved digest"
        raise GateError(f"pytest harness {reason}")


def check_candidate(run: EvidenceRun) -> str:
    artifact = file_digest(run.artifact)
    if run.provenance is None:
        if not matches(FINGERPRINT, run.candidate) or run.candidate != artifact:
            raise GateError("artifact digest differs from the expected candidate")
    else:
        build = read_json(run.provenance, "protected build provenance", max_bytes=MAX_RECORD_BYTES)
        if build != {"source": run.candidate, "artifact": artifact}:
            raise GateError("protected build provenance does not match the candidate and artifact")
    return artifact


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


def run_test(run: EvidenceRun, runner: Runner, directory: Path) -> PytestResult:
    report = directory / "pytest.json"
    overridden = {"PYTEST_ADDOPTS", "PYTEST_PLUGINS", "PYTEST_DISABLE_PLUGIN_AUTOLOAD"}
    environment = {key: value for key, value in os.environ.items() if key not in overridden}
    environment["PYTEST_DISABLE_PLUGIN_AUTOLOAD"] = "1"
    environment["DELIVERY_ASSURANCE_TEST_ARTIFACT"] = str(run.artifact)
    command = [
        str(runner.python),
        "-I",
        "-B",
        "-X",
        f"pycache_prefix={directory / 'bytecode'}",
        "-m",
        "delivery_assurance_pytest_worker",
        str(report),
        run.selection.test,
        str(runner.config),
        runner.version,
        runner.toolchain_digest,
    ]
    with (directory / "pytest.log").open("wb") as log:
        try:
            # Python and its verification module come from the protected runner specification.
            with subprocess.Popen(  # noqa: S603
                command,
                cwd=run.root,
                env=environment,
                stdin=subprocess.DEVNULL,
                stdout=log,
                stderr=subprocess.STDOUT,
                start_new_session=os.name == "posix",
            ) as process:
                try:
                    status = process.wait(timeout=run.timeout)
                except (subprocess.TimeoutExpired, KeyboardInterrupt):
                    stop_process(process)
                    raise
        except (OSError, subprocess.TimeoutExpired, KeyboardInterrupt) as error:
            log.write(f"\npytest execution incomplete: {error}\n".encode())
            return PytestResult("incomplete", "pytest execution did not complete")
    if status:
        return PytestResult("incomplete", f"pytest worker exited {status}, inspect the runner log")
    return observe_test(report, run.selection.test)


def produce(run: EvidenceRun, runner: Runner) -> Path:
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


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("--root", type=Path, required=True, help="protected test harness checkout")
    parser.add_argument("--runner", type=Path, required=True, help="protected runner specification")
    parser.add_argument("--artifact", type=Path, required=True, help="release artifact file")
    parser.add_argument("--candidate", type=nonblank, required=True)
    parser.add_argument("--environment", type=nonblank, required=True)
    parser.add_argument("--criterion", required=True)
    parser.add_argument("--test", required=True, help="exact pytest node ID")
    parser.add_argument("--config", type=Path, help="criteria discovery JSON used at generation")
    parser.add_argument("--output", type=Path, required=True, help="protected evidence directory")
    parser.add_argument("--timeout", type=positive_int, default=300)
    parser.add_argument("--provenance", type=Path, help="protected source-to-artifact receipt")
    args = parser.parse_args(argv)
    try:
        runner = Runner.load(args.runner)
        run = EvidenceRun(
            args.root.resolve(),
            TestSelection(args.criterion, args.test),
            args.artifact.resolve(),
            args.candidate,
            args.environment,
            args.output.resolve(),
            args.timeout,
            args.provenance,
            criteria_config(args.root, args.config),
        )
        print(produce(run, runner))  # noqa: T201 — callers use the fresh run directory.
    except (GateError, ConfigurationError, OSError, argparse.ArgumentTypeError) as error:
        print(f"delivery-assurance pytest-evidence: {error}", file=sys.stderr)  # noqa: T201
        return 2
    return 0
