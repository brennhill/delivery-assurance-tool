"""TruDAG entry point for evidence published by the protected pytest runner."""

import json
import os
import pathlib
import typing

from delivery_assurance.evidence.test_run import test_run_service as evidence
from delivery_assurance.platform import documents as core
from delivery_assurance.platform.digests import file_digest

# Match the pinned TruDAG plugin signature without importing TruDAG for other commands.
yaml: typing.TypeAlias = str | int | float | bool | list["yaml"] | dict[str, "yaml"]  # noqa: PYI042


def run_directory(evidence_dir: pathlib.Path, ident: str) -> pathlib.Path:
    """Return the producer run directory holding ``ident``'s evidence.

    The variable may name one producer run, or the ``--output`` parent of several runs so that
    one gate run can verify several pytest evaluations. A parent must hold exactly one run for
    each evaluation, so an older run can never be picked over a newer one.
    """
    if (evidence_dir / f"{ident}.json").is_file():
        return evidence_dir
    runs = sorted(path.parent for path in evidence_dir.glob(f"*/{ident}.json"))
    if len(runs) > 1:
        raise core.GateError(f"{evidence_dir} holds {len(runs)} pytest runs for {ident}")
    if not runs:
        raise core.GateError(f"{evidence_dir} holds no pytest evidence for {ident}")
    return runs[0]


def pytest_evidence(configuration: dict[str, yaml]) -> tuple[float, list[Exception | Warning]]:
    try:
        evidence_dir = os.environ.get(evidence.EVIDENCE_DIR)
        if not evidence_dir:
            raise core.GateError(
                f"set {evidence.EVIDENCE_DIR} to the protected pytest run directory"
            )
        ident = configuration.get("id")
        if not isinstance(ident, str) or not core.matches(core.STABLE_ID, ident):
            raise core.GateError("invalid pytest evaluation ID")
        directory = run_directory(pathlib.Path(evidence_dir).resolve(), ident)
        receipt_path = directory / f"{ident}.json"
        receipt = core.read_json(
            receipt_path, "protected pytest evidence", max_bytes=evidence.MAX_RECORD_BYTES
        )
        if not isinstance(receipt, dict) or receipt.get("id") != ident:
            raise core.GateError("pytest evidence has the wrong evaluation identity")
        verify_bindings(receipt.get("runner_digest"), receipt.get("artifact"))
        expected = configuration.get("tests")
        verification = receipt.get("verification")
        test = verification.get("test") if isinstance(verification, dict) else None
        if not isinstance(test, str) or expected != [test]:
            raise core.GateError("pytest evidence has the wrong test identity")
        if receipt.get("log_digest") != file_digest(directory / "pytest.log"):
            raise core.GateError("protected pytest log digest does not match the evidence")
        outcome = receipt.get("outcome")
        if outcome not in ("pass", "fail", "skipped", "incomplete"):
            raise core.GateError("invalid protected pytest outcome")
        verify_observation(directory, test, outcome, receipt.get("observation_digest"))
        receipt["evidence"] = str(receipt_path)
        results = os.environ.get(core.RESULTS_FILE)
        if results:
            with pathlib.Path(results).open("a", encoding="utf-8") as output:
                output.write(json.dumps(receipt) + "\n")
        return float(outcome == "pass"), []
    except (core.GateError, OSError) as error:
        return 0.0, [Warning(str(error))]


def verify_bindings(runner: object, artifact: object) -> None:
    if not core.matches(core.FINGERPRINT, runner):
        raise core.GateError("pytest evidence has no valid runner digest")
    if not core.matches(core.FINGERPRINT, artifact):
        raise core.GateError("pytest evidence has no valid artifact digest")


def verify_observation(
    directory: pathlib.Path, test: str, outcome: str, expected_digest: object
) -> None:
    if expected_digest is None and outcome == "incomplete":
        return
    report = directory / "pytest.json"
    observation = evidence.observe_test(report, test)
    if expected_digest != observation.observation_digest:
        raise core.GateError("protected pytest observation digest does not match the evidence")
    if outcome != observation.outcome:
        raise core.GateError("protected pytest observation outcome disagrees with the evidence")
