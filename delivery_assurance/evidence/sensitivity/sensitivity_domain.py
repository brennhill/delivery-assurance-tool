"""Verify sensitivity receipts: proof that a required check fails when its subject is broken.

Receipts are keyed on the evaluation fingerprint and the fault digest, so they are reused until
the check, its declared inputs, or the fault changes. ``fault_runs`` produces them.
"""

from dataclasses import dataclass
from pathlib import Path

from delivery_assurance.gating.policy.policy_domain import Fault, Sensitivity, fault_digest
from delivery_assurance.platform.digests import file_digest
from delivery_assurance.platform.documents import GateError, read_json

RECEIPT_LIMIT_BYTES = 64 * 1024
DETECTED = "detected"


def _load_receipt(
    ident: str, fault: Fault, receipts: Path, policy_dir: Path
) -> tuple[object, str, str] | str:
    """Read a receipt with the digests it must match, or return why it cannot be used."""
    path = receipts / ident / f"{fault.id}.json"
    if not path.is_file():
        return f"fault {fault.id} has no receipt"
    try:
        receipt = read_json(path, "sensitivity receipt", max_bytes=RECEIPT_LIMIT_BYTES)
        expected_digest = fault_digest(fault, policy_dir)
        log_digest = file_digest(receipts / ident / fault.id / "pytest.log")
    except (GateError, OSError) as error:
        return f"fault {fault.id} receipt is unusable ({error})"
    return receipt, expected_digest, log_digest


@dataclass(frozen=True)
class ReceiptScope:
    """What a sensitivity receipt must match to count for one gated evaluation."""

    ident: str
    fingerprint: str
    test: str | None
    """The test the validator result reports; receipts from any other test prove nothing."""
    receipts: Path | None
    policy_dir: Path


def _receipt_problem(scope: ReceiptScope, fault: Fault, receipts: Path) -> str | None:
    loaded = _load_receipt(scope.ident, fault, receipts, scope.policy_dir)
    if isinstance(loaded, str):
        return loaded
    receipt, expected_digest, log_digest = loaded
    if not isinstance(receipt, dict):
        return f"fault {fault.id} receipt is not a JSON object"
    detail = receipt.get("detail")
    problems = (
        (receipt.get("evaluation") != scope.ident, "receipt is for another evaluation"),
        (
            receipt.get("test") != scope.test,
            f"receipt is for test {receipt.get('test')!r}, not the gated test",
        ),
        (
            receipt.get("fingerprint") != scope.fingerprint
            or receipt.get("fault_digest") != expected_digest,
            "receipt is stale, rerun sensitivity",
        ),
        (receipt.get("log_digest") != log_digest, "log does not match its receipt"),
        (
            receipt.get("outcome") != DETECTED,
            f"was {receipt.get('outcome')}" + (f": {detail}" if detail else ""),
        ),
    )
    return next((f"fault {fault.id} {message}" for failed, message in problems if failed), None)


def check_sensitivity(scope: ReceiptScope, sensitivity: Sensitivity) -> dict[str, str]:
    """Return each fault's status: ``detected`` or the reason its receipt does not count."""
    if scope.receipts is None:
        return {fault.id: "no sensitivity receipts were supplied" for fault in sensitivity.faults}
    if scope.test is None:
        reason = "the validator result names no test to bind sensitivity receipts to"
        return dict.fromkeys((fault.id for fault in sensitivity.faults), reason)
    receipts = scope.receipts
    return {
        fault.id: _receipt_problem(scope, fault, receipts) or DETECTED
        for fault in sensitivity.faults
    }


def tested_by(result: dict[str, object] | None) -> str | None:
    """Return the test a validator result reports, from its ``test`` verification scope."""
    scope = result.get("verification") if result is not None else None
    if isinstance(scope, dict) and scope.get("kind") == "test":
        test = scope.get("test")
        return test if isinstance(test, str) and test else None
    return None
