"""Exact native pytest-case evidence for protected Outcome Contracts controllers.

The controller owns execution isolation, actual input/environment attestation and protected
storage. This adapter does not establish those authorities. It interprets one completed
framework-native test boundary (not arbitrary assertions in a test), verifies the exact case and
emits a write-once receipt for the existing store.
"""

import hashlib
import json
from collections.abc import Mapping
from datetime import UTC, datetime
from pathlib import Path

from delivery_assurance.outcomes.contract.contract_domain import (
    Admission,
    ExtensionValidator,
    approved_native_oracle,
    revalidate_inventory_extensions,
)
from delivery_assurance.outcomes.native_receipt.gateways.native_pytest_case import (
    run_native_case,
)
from delivery_assurance.outcomes.native_receipt.native_receipt_domain import (
    ADAPTER,
    CAPABILITY,
    MAX_NATIVE_LOG_BYTES,
    MAX_NATIVE_REPORT_BYTES,
    ExecutionInputs,
    NativeRun,
    exact_outcome,
)
from delivery_assurance.outcomes.outcome_declaration.outcome_declaration_domain import (
    Declaration,
    mapping,
    outcome_digest,
    prose,
    require,
)
from delivery_assurance.outcomes.outcome_declaration.outcome_declaration_service import contained
from delivery_assurance.outcomes.phase_evidence.phase_evidence_domain import (
    ApprovedInput,
    PhaseScope,
)
from delivery_assurance.outcomes.phase_evidence.phase_evidence_service import (
    ProtectedFileEvidence,
)
from delivery_assurance.platform.documents import FINGERPRINT, matches

DEFAULT_NATIVE_TIMEOUT_SECONDS = 60


def run_pytest_case(
    python: str | Path,
    checkout: Path,
    selector: str,
    inputs: ExecutionInputs,
    *,
    timeout: int = DEFAULT_NATIVE_TIMEOUT_SECONDS,
) -> NativeRun:
    """Run the native reporting recipe in an already isolated worker environment.

    The controller selects the interpreter and read-only/isolated candidate checkout;
    it must verify ExecutionInputs against the actual worker before invoking this.
    Nothing from an Outcome Contract is a shell command or environment override.
    """
    root = checkout.resolve(strict=True)
    parts = selector.split("::", 1)
    require(
        len(parts) == 2  # noqa: PLR2004 — a file and a case name.
        and parts[0].endswith(".py")
        and not parts[0].startswith("-")
        and parts[1],
        "exact pytest case required",
    )
    require(contained(root, parts[0]).is_file(), "missing exact native test source")
    require(type(timeout) is int and timeout > 0, "invalid native test timeout")
    started = datetime.now(UTC)
    output = run_native_case(
        str(python),
        root,
        selector,
        timeout,
        max_report_bytes=MAX_NATIVE_REPORT_BYTES,
        max_log_bytes=MAX_NATIVE_LOG_BYTES,
    )
    return NativeRun(
        inputs, started, datetime.now(UTC), output.returncode, output.report, output.log
    )


def assertion_definition(admission: Admission, name: str, checkout: Path) -> str:
    """Digest the approved oracle; the case selector may differ, its implementation must not."""
    proof = admission.proofs[name]
    files = {
        file: hashlib.sha256(contained(checkout, file).read_bytes()).hexdigest()
        for file in proof["definition_files"]
    }
    require(files == admission.proof_inputs[name], "native oracle files changed after admission")
    return approved_native_oracle(admission, name)


def _write_once(path: Path, payload: bytes) -> None:
    if path.exists():
        require(
            path.is_file() and path.read_bytes() == payload,
            "conflicting protected receipt/artifact",
        )
    else:
        with path.open("xb") as stream:
            stream.write(payload)


def _artifact(store: Path, payload: bytes, suffix: str) -> dict[str, str]:
    sha = hashlib.sha256(payload).hexdigest()
    name = sha + suffix
    _write_once(contained(store, name), payload)
    return {"ref": name, "sha256": "sha256:" + sha}


def _check_run(
    proof: Declaration, scope: PhaseScope, approved: ApprovedInput, run: NativeRun
) -> None:
    require(
        proof["adapter"] == ADAPTER and proof["decision"] == scope.decision,
        "unsupported native adapter or phase",
    )
    require(
        len(proof["assertions"]) == 1,
        "exact native test must be one approved assertion boundary",
    )
    require(set(proof.get("requires", ())) <= {CAPABILITY}, "unsupported native capability")
    expected = ExecutionInputs(
        scope.candidate,
        scope.environment,
        approved.adapter_digest,
        approved.input_digest,
        approved.candidate_components,
    )
    require(run.inputs == expected, "native execution inputs do not match approved scope")
    require(
        all(matches(FINGERPRINT, v) for v in (approved.adapter_digest, approved.input_digest)),
        "invalid attested digest",
    )
    require(
        run.started_at.tzinfo is not None
        and run.finished_at.tzinfo is not None
        and run.started_at <= run.finished_at <= datetime.now(UTC),
        "invalid native execution times",
    )
    require(
        len(run.report) <= MAX_NATIVE_REPORT_BYTES and len(run.log) <= MAX_NATIVE_LOG_BYTES,
        "oversized native evidence",
    )


def _check_control(admission: Admission, proof: Declaration, oracle: str, checkout: Path) -> None:
    """Require a negative control to be a distinct case of its positive's native oracle."""
    against = proof["control"]["against"]
    positive = admission.proofs[against]
    require(
        positive["adapter"] == ADAPTER
        and positive["assertions"] == proof["assertions"]
        and positive["selector"] != proof["selector"]
        and oracle == assertion_definition(admission, against, checkout),
        "exact control is not a distinct case of the same native oracle",
    )


def issue_native_receipt(  # noqa: PLR0913, PLR0917 — the documented controller interface.
    admission: Admission,
    proof_name: str,
    scope: PhaseScope,
    approved: ApprovedInput,
    run: NativeRun,
    checkout: Path,
    protected_store: Path,
    run_id: str,
    *,
    authoritative_artifacts: Mapping[str, bytes] | None = None,
    extension_validators: Mapping[str, ExtensionValidator] | None = None,
) -> Path:
    """Issue a receipt only after independently attested actual inputs and exact native result agree.

    The calling controller must prevent ordinary runner/candidate writes to the store.
    This API is not a candidate CLI and no test report authenticates its own scope.
    """
    revalidate_inventory_extensions(admission, extension_validators)
    proof = admission.proofs[proof_name]
    _check_run(proof, scope, approved, run)
    outcome = exact_outcome(run.report, proof["selector"], run.returncode)
    oracle = assertion_definition(admission, proof_name, checkout)
    if proof["mode"] == "negative-control":
        _check_control(admission, proof, oracle, checkout)
    store = protected_store.resolve(strict=True)
    require(store.is_dir(), "missing protected evidence store")
    artifacts = {
        "native-report": _artifact(store, run.report, ".native.json"),
        "native-log": _artifact(store, run.log, ".native.log"),
    }
    if authoritative_artifacts:
        require(
            all(name.startswith("observation-") for name in authoritative_artifacts),
            "invalid authoritative artifact name",
        )
        require(
            not set(authoritative_artifacts) & artifacts.keys(),
            "duplicate native artifact identity",
        )
        artifacts.update(
            {
                name: _artifact(store, content, ".observation")
                for name, content in authoritative_artifacts.items()
            }
        )
    if approved.execution is not None:
        require(approved.execution.run_id == run_id, "native run generation mismatch")
    payload = {
        "selector": proof["selector"],
        "exit_code": run.returncode,
        "outcome": outcome,
        "report": "native-report",
    }
    receipt: Declaration = {
        "version": 1,
        "receipt_id": outcome_digest(
            [run_id, proof_name, scope.candidate, scope.environment, scope.decision], "native-run"
        ),
        "issuer": prose(approved.issuer),
        "proof": proof_name,
        "adapter": ADAPTER,
        "adapter_digest": run.inputs.adapter_digest,
        "definition": admission.definition_digests[proof_name],
        "candidate": run.inputs.candidate,
        "candidate_components": run.inputs.candidate_components,
        "environment": run.inputs.environment,
        "input_digest": run.inputs.input_digest,
        "selector": proof["selector"],
        "scenario": proof["scenario"],
        "mode": proof["mode"],
        "run_id": prose(run_id),
        "phase": scope.decision,
        "started_at": run.started_at.isoformat(),
        "finished_at": run.finished_at.isoformat(),
        "execution": "completed",
        "observations": [
            {
                "id": proof["assertions"][0],
                "outcome": outcome,
                "assertion_definition": oracle,
                "boundaries": list(proof["observes"]),
                "evidence": sorted(artifacts),
            }
        ],
        "artifacts": artifacts,
    }
    if admission.extension_digests:
        receipt["inventory_extensions"] = admission.extension_digests
    if CAPABILITY in proof.get("requires", ()):
        receipt["capabilities"] = {CAPABILITY: payload}
    target = contained(
        store,
        ProtectedFileEvidence.receipt_name(
            proof_name, scope, run_id if approved.execution is not None else None
        ),
    )
    _write_once(target, (json.dumps(receipt, sort_keys=True) + "\n").encode())
    return target


def verify_native_capability(
    proof: Declaration, payload: object, receipt: Declaration, artifacts: dict[str, str]
) -> bool:
    """Protected capability verifier rechecks actual native report, not a boolean label."""
    capability = mapping(payload, ("selector", "exit_code", "outcome", "report"))
    require(
        capability["selector"] == proof["selector"]
        and proof["adapter"] == ADAPTER
        and capability["report"] in artifacts
        and type(capability["exit_code"]) is int,
        "native capability scope mismatch",
    )
    path = Path(artifacts[capability["report"]])
    require(path.stat().st_size <= MAX_NATIVE_REPORT_BYTES, "oversized native report")
    actual = exact_outcome(path.read_bytes(), capability["selector"], capability["exit_code"])
    require(
        actual == capability["outcome"]
        and len(receipt["observations"]) == 1
        and receipt["observations"][0]["outcome"] == actual,
        "native capability result mismatch",
    )
    return True
