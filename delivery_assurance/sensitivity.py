"""Verify sensitivity receipts: proof that a required check fails when its subject is broken.

Receipts are keyed on the evaluation fingerprint and the fault digest, so they are reused until
the check, its declared inputs, or the fault changes. ``fault_runs`` produces them.
"""

from pathlib import Path

from delivery_assurance.core import GateError, read_json
from delivery_assurance.inputs import file_digest
from delivery_assurance.policy import Fault, Sensitivity, fault_digest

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


def _receipt_problem(
    ident: str, fingerprint: str, fault: Fault, receipts: Path, policy_dir: Path
) -> str | None:
    loaded = _load_receipt(ident, fault, receipts, policy_dir)
    if isinstance(loaded, str):
        return loaded
    receipt, expected_digest, log_digest = loaded
    if not isinstance(receipt, dict) or receipt.get("evaluation") != ident:
        return f"fault {fault.id} receipt is for another evaluation"
    if receipt.get("fingerprint") != fingerprint or receipt.get("fault_digest") != expected_digest:
        return f"fault {fault.id} receipt is stale, rerun sensitivity"
    if receipt.get("log_digest") != log_digest:
        return f"fault {fault.id} log does not match its receipt"
    if receipt.get("outcome") != DETECTED:
        detail = receipt.get("detail")
        return f"fault {fault.id} was {receipt.get('outcome')}" + (f": {detail}" if detail else "")
    return None


def check_sensitivity(
    ident: str,
    fingerprint: str,
    sensitivity: Sensitivity,
    receipts: Path | None,
    policy_dir: Path,
) -> dict[str, str]:
    """Return each fault's status: ``detected`` or the reason its receipt does not count."""
    if receipts is None:
        return {fault.id: "no sensitivity receipts were supplied" for fault in sensitivity.faults}
    return {
        fault.id: _receipt_problem(ident, fingerprint, fault, receipts, policy_dir) or DETECTED
        for fault in sensitivity.faults
    }
