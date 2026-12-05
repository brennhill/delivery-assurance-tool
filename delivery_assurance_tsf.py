"""TruDAG entry point for evidence published by the protected pytest runner."""

import json
import os
import pathlib
import typing

import delivery_assurance as gate
import delivery_assurance_pytest as adapter

# Match the pinned TruDAG plugin signature without importing TruDAG for other commands.
yaml: typing.TypeAlias = str | int | float | bool | list["yaml"] | dict[str, "yaml"]  # noqa: PYI042


def pytest_evidence(configuration: dict[str, yaml]) -> tuple[float, list[Exception | Warning]]:
    try:
        evidence_dir = os.environ.get(adapter.EVIDENCE_DIR)
        if not evidence_dir:
            raise gate.GateError(
                f"set {adapter.EVIDENCE_DIR} to the protected pytest run directory"
            )
        ident = configuration.get("id")
        if not isinstance(ident, str) or not gate.matches(gate.STABLE_ID, ident):
            raise gate.GateError("invalid pytest evaluation ID")
        directory = pathlib.Path(evidence_dir).resolve()
        receipt_path = directory / f"{ident}.json"
        receipt = gate.read_json(
            receipt_path, "protected pytest evidence", max_bytes=adapter.MAX_RECORD_BYTES
        )
        if not isinstance(receipt, dict) or receipt.get("id") != ident:
            raise gate.GateError("pytest evidence has the wrong evaluation identity")
        verify_bindings(receipt.get("runner_digest"), receipt.get("artifact"))
        expected = configuration.get("tests")
        verification = receipt.get("verification")
        test = verification.get("test") if isinstance(verification, dict) else None
        if not isinstance(test, str) or expected != [test]:
            raise gate.GateError("pytest evidence has the wrong test identity")
        if receipt.get("log_digest") != adapter.file_digest(directory / "pytest.log"):
            raise gate.GateError("protected pytest log digest does not match the evidence")
        outcome = receipt.get("outcome")
        if outcome not in ("pass", "fail", "skipped", "incomplete"):
            raise gate.GateError("invalid protected pytest outcome")
        verify_observation(directory, test, outcome, receipt.get("observation_digest"))
        receipt["evidence"] = str(receipt_path)
        results = os.environ.get(gate.RESULTS_FILE)
        if results:
            with pathlib.Path(results).open("a", encoding="utf-8") as output:
                output.write(json.dumps(receipt) + "\n")
        return float(outcome == "pass"), []
    except (gate.GateError, OSError) as error:
        return 0.0, [Warning(str(error))]


def verify_bindings(runner: object, artifact: object) -> None:
    if not gate.matches(gate.FINGERPRINT, runner):
        raise gate.GateError("pytest evidence has no valid runner digest")
    if not gate.matches(gate.FINGERPRINT, artifact):
        raise gate.GateError("pytest evidence has no valid artifact digest")


def verify_observation(
    directory: pathlib.Path, test: str, outcome: str, expected_digest: object
) -> None:
    if expected_digest is None and outcome == "incomplete":
        return
    report = directory / "pytest.json"
    observation = adapter.observe_test(report, test)
    if expected_digest != observation.observation_digest:
        raise gate.GateError("protected pytest observation digest does not match the evidence")
    if outcome != observation.outcome:
        raise gate.GateError("protected pytest observation outcome disagrees with the evidence")
