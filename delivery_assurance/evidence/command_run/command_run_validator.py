"""TruDAG entry point for evidence published by ``delivery-assurance evidence run``.

The evaluation's TSF configuration declares its ``id``, the reviewed ``command`` argument list,
the ``fingerprint`` the policy expects and, when a JUnit testcase decides, its ``testcase``.
"""

import json
import os
import pathlib

from delivery_assurance.evidence.command_run import command_run_service as evidence
from delivery_assurance.evidence.command_run.command_run_domain import command_verdict
from delivery_assurance.evidence.test_run.test_run_service import MAX_RECORD_BYTES, run_directory
from delivery_assurance.platform import documents as core
from delivery_assurance.platform.digests import file_digest
from delivery_assurance.platform.documents import yaml


def _expected(configuration: dict[str, yaml]) -> tuple[str, list[str], str, str | None]:
    ident = configuration.get("id")
    if not isinstance(ident, str) or not core.matches(core.STABLE_ID, ident):
        raise core.GateError("invalid command evaluation ID")
    command = configuration.get("command")
    if not isinstance(command, list) or not command or not core.nonblank_strings(command):
        raise core.GateError("command evaluation needs a nonempty command argument list")
    fingerprint = configuration.get("fingerprint")
    if not isinstance(fingerprint, str) or not core.matches(core.FINGERPRINT, fingerprint):
        raise core.GateError("command evaluation needs a SHA-256 fingerprint")
    testcase = configuration.get("testcase")
    if testcase is not None and not isinstance(testcase, str):
        raise core.GateError("command evaluation testcase must be a string")
    return ident, [str(part) for part in command], fingerprint, testcase


def _verify_record(
    record: object, directory: pathlib.Path, expected: tuple[str, list[str], str, str | None]
) -> dict[str, object]:
    ident, command, _, testcase = expected
    if not isinstance(record, dict) or record.get("id") != ident:
        raise core.GateError("command evidence has the wrong evaluation identity")
    if record.get("command") != command:
        raise core.GateError("command evidence ran another command")
    if not core.matches(core.FINGERPRINT, record.get("artifact")):
        raise core.GateError("command evidence has no valid artifact digest")
    if record.get("log_digest") != file_digest(directory / evidence.LOG_NAME):
        raise core.GateError("command log digest does not match the evidence")
    junit = record.get("junit")
    observed = junit.get("testcase") if isinstance(junit, dict) else None
    if observed != testcase:
        raise core.GateError("command evidence has the wrong JUnit testcase")
    exit_code = record.get("exit_code")
    if exit_code is not None and type(exit_code) is not int:
        raise core.GateError("command evidence has an invalid exit code")
    outcome, _ = command_verdict(
        is_completed=record.get("status") == "exited",
        exit_code=exit_code,
        testcase_outcome=evidence.verify_junit(directory, junit),
    )
    if record.get("outcome") != outcome:
        raise core.GateError("command evidence outcome disagrees with its observations")
    return record


def command_evidence(configuration: dict[str, yaml]) -> tuple[float, list[Exception | Warning]]:
    try:
        evidence_dir = os.environ.get(evidence.COMMAND_EVIDENCE_DIR)
        if not evidence_dir:
            raise core.GateError(
                f"set {evidence.COMMAND_EVIDENCE_DIR} to the command evidence directory"
            )
        expected = _expected(configuration)
        directory = run_directory(pathlib.Path(evidence_dir).resolve(), expected[0], "command")
        record_path = directory / f"{expected[0]}.json"
        record = core.read_json(record_path, "command evidence", max_bytes=MAX_RECORD_BYTES)
        result = _verify_record(record, directory, expected)
        result["fingerprint"] = expected[2]
        result["evidence"] = str(record_path)
        results = os.environ.get(core.RESULTS_FILE)
        if results:
            with pathlib.Path(results).open("a", encoding="utf-8") as output:
                output.write(json.dumps(result) + "\n")
        return float(result["outcome"] == "pass"), []
    except (core.GateError, OSError) as error:
        return 0.0, [Warning(str(error))]
