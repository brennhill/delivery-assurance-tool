"""TruDAG entry point for evidence published by the protected pytest runner."""

import json
import os
import pathlib

from delivery_assurance.evidence.test_run import test_run_service as evidence
from delivery_assurance.evidence.test_run.test_run_domain import (
    OUTCOMES,
    RunOutcome,
    combine_runs,
    run_directory_name,
)
from delivery_assurance.gating.policy.policy_domain import valid_run_count
from delivery_assurance.platform import documents as core
from delivery_assurance.platform.digests import file_digest
from delivery_assurance.platform.documents import yaml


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
        directory = evidence.run_directory(pathlib.Path(evidence_dir).resolve(), ident)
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
        outcome = receipt.get("outcome")
        if outcome not in OUTCOMES:
            raise core.GateError("invalid protected pytest outcome")
        verify_runs(directory, test, receipt)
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


RUN_FIELDS = frozenset({"outcome", "detail", "log_digest", "observation_digest"})


def _run_outcome(directory: pathlib.Path, test: str, entry: object) -> RunOutcome:
    """Check one recorded run against its own log and observation and return its outcome."""
    if (
        not isinstance(entry, dict)
        or entry.keys() != RUN_FIELDS
        or entry["outcome"] not in OUTCOMES
        or not isinstance(entry["detail"], str | None)
    ):
        raise core.GateError("pytest evidence has missing or inconsistent run data")
    if entry["log_digest"] != file_digest(directory / "pytest.log"):
        raise core.GateError("protected pytest log digest does not match the evidence")
    verify_observation(directory, test, entry["outcome"], entry["observation_digest"])
    return RunOutcome(entry["outcome"], entry["detail"])


def verify_runs(directory: pathlib.Path, test: str, receipt: dict[str, object]) -> None:
    """Check every recorded run, then require the record's outcome to be their combination."""
    runs = receipt.get("runs")
    count = receipt.get("run_count")
    if not isinstance(runs, list) or not valid_run_count(count) or len(runs) != count:
        raise core.GateError("pytest evidence has missing or inconsistent run data")
    observed = [
        _run_outcome(directory / run_directory_name(number, len(runs)), test, entry)
        for number, entry in enumerate(runs, 1)
    ]
    combined = combine_runs(observed)
    if (combined.outcome, combined.detail) != (receipt.get("outcome"), receipt.get("detail")):
        raise core.GateError("pytest evidence outcome disagrees with its recorded runs")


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
