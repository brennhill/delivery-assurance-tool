"""Verify sensitivity receipts: proof that a required check fails when its subject is broken.

Receipts are keyed on the evaluation fingerprint and the fault digest, so they are reused until
the check, its declared inputs, or the fault changes. A patch fault's receipt also records the
digest of every file the patch modifies, so editing a patched file makes the receipt stale.
Generated mutants are summarized in one receipt that is checked against regeneration from the
current source. ``produce_receipts`` writes them.
"""

import re
from dataclasses import dataclass
from fractions import Fraction
from pathlib import Path

from delivery_assurance.evidence.mutation.mutation_domain import Mutant, generate_mutants
from delivery_assurance.gating.policy.policy_domain import (
    Fault,
    Generate,
    Sensitivity,
    fault_digest,
    is_repository_path,
)
from delivery_assurance.platform.digests import file_digest
from delivery_assurance.platform.documents import GateError, read_json

RECEIPT_LIMIT_BYTES = 64 * 1024
SUMMARY_LIMIT_BYTES = 1024 * 1024
SOURCE_LIMIT_BYTES = 1024 * 1024
DETECTED = "detected"
UNDETECTED = "undetected"
INCOMPLETE_OUTCOME = "incomplete"
GENERATED = "@generated"
"""Status key of generated mutants; ``@`` keeps it apart from every stable fault ID."""
GENERATED_DIR = ".generated"
SURVIVOR_LIST_LIMIT = 20
_HUNK = re.compile(r"@@ -\d+(?:,(\d+))? \+\d+(?:,(\d+))? @@")


def receipt_file(receipts: Path, ident: str, key: str) -> Path:
    """Return where the receipt for a fault ID, or for ``GENERATED``, is published."""
    name = f"{GENERATED_DIR}.json" if key == GENERATED else f"{key}.json"
    return receipts / ident / name


def _header_path(raw: str) -> str | None:
    """Return the repository path of a ``---``/``+++`` header, or None for ``/dev/null``."""
    name = raw.split("\t", 1)[0].rstrip()
    if name == "/dev/null":
        return None
    prefix, _, path = name.partition("/")
    if name.startswith('"') or not prefix or not is_repository_path(path):
        raise GateError(f"fault patch names an unsupported path {name!r}")
    return path


def _skip_hunk(lines: list[str], index: int, old: int, new: int) -> int:
    """Return the index after a hunk body, so removed ``---`` lines are never read as headers."""
    while index < len(lines) and (old > 0 or new > 0):
        marker = lines[index][:1]
        old -= marker in {" ", "-", ""}
        new -= marker in {" ", "+", ""}
        index += 1
    return index


def patched_paths(patch: str) -> tuple[str, ...]:
    """Return the existing files a unified diff modifies, as repository-relative paths."""
    lines = patch.splitlines()
    paths: set[str] = set()
    index = 0
    while index < len(lines):
        hunk = _HUNK.match(lines[index])
        if hunk is not None:
            old, new = (int(count) if count is not None else 1 for count in hunk.groups())
            index = _skip_hunk(lines, index + 1, old, new)
        elif lines[index].startswith("--- ") and "".join(lines[index + 1 : index + 2]).startswith(
            "+++ "
        ):
            before = _header_path(lines[index][4:])
            if before is not None:
                after = _header_path(lines[index + 1][4:])
                paths.update(path for path in (before, after) if path is not None)
            index += 2
        else:
            index += 1
    return tuple(sorted(paths))


def _source_file(root: Path, path: str) -> Path:
    file = root / path
    if not file.resolve().is_relative_to(root.resolve()) or not file.is_file():
        raise GateError(f"{path} is missing from the source checkout")
    return file


def patched_file_digests(root: Path, paths: tuple[str, ...]) -> dict[str, str]:
    """Digest each repository file in ``paths``; a missing or escaping file is an error."""
    digests = {}
    for path in paths:
        try:
            digests[path] = file_digest(_source_file(root, path))
        except OSError:
            raise GateError(f"could not read {path} in the source checkout") from None
    return digests


def _read_text(path: Path, label: str) -> str:
    try:
        with path.open("rb") as stream:
            data = stream.read(SOURCE_LIMIT_BYTES + 1)
        text = data.decode("utf-8")
    except (OSError, UnicodeDecodeError):
        raise GateError(f"could not read {label} as UTF-8") from None
    if len(data) > SOURCE_LIMIT_BYTES:
        raise GateError(f"{label} exceeds {SOURCE_LIMIT_BYTES} bytes")
    return text


def read_patch(policy_dir: Path, fault: Fault) -> tuple[str, ...]:
    """Return the repository files a patch fault modifies."""
    return patched_paths(_read_text(policy_dir / str(fault.patch), f"fault patch {fault.patch!r}"))


def read_subjects(root: Path, paths: tuple[str, ...]) -> dict[str, str]:
    """Read the Python files mutants are generated from."""
    return {path: _read_text(_source_file(root, path), path) for path in paths}


def _freshness_problem(
    recorded: object, paths: tuple[str, ...], source_root: Path | None
) -> str | None:
    """Return why recorded patched-file digests no longer describe the source checkout."""
    if source_root is None:
        return "has no source checkout to compare patched files with, pass --source-root"
    if not isinstance(recorded, dict) or set(recorded) != set(paths):
        return "receipt does not record the patched files, rerun sensitivity"
    for path in paths:
        try:
            current = patched_file_digests(source_root, (path,))[path]
        except GateError:
            return f"patched file {path} is missing, rerun sensitivity"
        if recorded[path] != current:
            return f"patched file {path} changed since the receipt, rerun sensitivity"
    return None


def _load_receipt(
    ident: str, fault: Fault, receipts: Path, policy_dir: Path
) -> tuple[object, str, str] | str:
    """Read a receipt with the digests it must match, or return why it cannot be used."""
    path = receipt_file(receipts, ident, fault.id)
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
    source_root: Path | None = None
    """The checkout whose files patch faults and generated mutants must still match."""


def _patch_problem(scope: ReceiptScope, fault: Fault, receipt: dict[str, object]) -> str | None:
    if fault.patch is None:
        return None
    try:
        paths = read_patch(scope.policy_dir, fault)
    except GateError as error:
        return f"receipt is unusable ({error})"
    return _freshness_problem(receipt.get("patched_files"), paths, scope.source_root)


def _identity_problem(scope: ReceiptScope, receipt: dict[str, object]) -> str | None:
    if receipt.get("evaluation") != scope.ident:
        return "receipt is for another evaluation"
    if receipt.get("test") != scope.test:
        return f"receipt is for test {receipt.get('test')!r}, not the gated test"
    if receipt.get("fingerprint") != scope.fingerprint:
        return "receipt is stale, rerun sensitivity"
    return None


def _receipt_problem(scope: ReceiptScope, fault: Fault, receipts: Path) -> str | None:
    loaded = _load_receipt(scope.ident, fault, receipts, scope.policy_dir)
    if isinstance(loaded, str):
        return loaded
    receipt, expected_digest, log_digest = loaded
    if not isinstance(receipt, dict):
        return f"fault {fault.id} receipt is not a JSON object"
    detail = receipt.get("detail")
    problem = (
        _identity_problem(scope, receipt)
        or (
            "receipt is stale, rerun sensitivity"
            if receipt.get("fault_digest") != expected_digest
            else None
        )
        or _patch_problem(scope, fault, receipt)
        or ("log does not match its receipt" if receipt.get("log_digest") != log_digest else None)
        or (
            f"was {receipt.get('outcome')}" + (f": {detail}" if detail else "")
            if receipt.get("outcome") != DETECTED
            else None
        )
    )
    return None if problem is None else f"fault {fault.id} {problem}"


def _listing(name: str, labels: list[str]) -> str:
    if not labels:
        return ""
    shown = ", ".join(labels[:SURVIVOR_LIST_LIMIT])
    more = len(labels) - SURVIVOR_LIST_LIMIT
    return f"; {name}: {shown}" + (f" (+{more} more)" if more > 0 else "")


def generated_verdict(
    mutants: tuple[Mutant, ...], outcomes: dict[str, str], minimum: Fraction
) -> tuple[str, str | None]:
    """Decide whether the check killed enough mutants: ``detected`` or why it did not.

    Only a detected mutant counts as killed, so an incomplete mutant lowers the kill ratio.
    """
    if not mutants:
        return INCOMPLETE_OUTCOME, "the generate paths yield no mutants"
    detected = sum(outcomes.get(mutant.id) == DETECTED for mutant in mutants)
    if Fraction(detected, len(mutants)) >= minimum:
        return DETECTED, None
    survivors = [mutant.label for mutant in mutants if outcomes.get(mutant.id) == UNDETECTED]
    unfinished = [
        mutant.label for mutant in mutants if outcomes.get(mutant.id) not in {DETECTED, UNDETECTED}
    ]
    detail = (
        f"kill ratio {detected}/{len(mutants)} is below {float(minimum):g}"
        + _listing("survivors", survivors)
        + _listing("incomplete", unfinished)
    )
    return (UNDETECTED if survivors else INCOMPLETE_OUTCOME), detail


def regenerate(source_root: Path, generate: Generate) -> tuple[Mutant, ...]:
    """Generate the mutants the policy's ``generate`` entry selects from the current files."""
    return generate_mutants(read_subjects(source_root, generate.paths), generate.max_mutants)


def _mutant_outcomes(
    recorded: object, mutants: tuple[Mutant, ...], logs: Path
) -> dict[str, str] | str:
    """Return each recorded mutant outcome, or why the record does not match the mutants."""
    if not isinstance(recorded, dict) or set(recorded) != {mutant.id for mutant in mutants}:
        return "generated mutants are stale, rerun sensitivity --generate"
    outcomes = {}
    for mutant in mutants:
        entry = recorded[mutant.id]
        try:
            log_digest = file_digest(logs / mutant.id / "pytest.log")
        except OSError:
            log_digest = None
        if not isinstance(entry, dict) or entry.get("log_digest") != log_digest:
            return f"mutant {mutant.id} log does not match its receipt"
        outcomes[mutant.id] = str(entry.get("outcome"))
    return outcomes


def _load_generated(
    scope: ReceiptScope, generate: Generate, receipts: Path
) -> tuple[dict[str, object], tuple[Mutant, ...]] | str:
    """Read the summary receipt and regenerate the mutants it must describe."""
    if scope.source_root is None:
        return "generated mutants have no source checkout to regenerate from, pass --source-root"
    path = receipt_file(receipts, scope.ident, GENERATED)
    if not path.is_file():
        return "generated mutants have no receipt, rerun sensitivity --generate"
    try:
        summary = read_json(path, "generated mutant receipt", max_bytes=SUMMARY_LIMIT_BYTES)
        mutants = regenerate(scope.source_root, generate)
    except GateError as error:
        return f"generated mutants are unusable ({error})"
    if not isinstance(summary, dict):
        return "generated mutant receipt is not a JSON object"
    return summary, mutants


def _generated_problem(scope: ReceiptScope, generate: Generate, receipts: Path) -> str | None:
    loaded = _load_generated(scope, generate, receipts)
    if isinstance(loaded, str):
        return loaded
    summary, mutants = loaded
    problem = _identity_problem(scope, summary) or _freshness_problem(
        summary.get("patched_files"), generate.paths, scope.source_root
    )
    if problem is not None:
        return f"generated mutants {problem}"
    logs = receipts / scope.ident / GENERATED_DIR
    outcomes = _mutant_outcomes(summary.get("mutants"), mutants, logs)
    if isinstance(outcomes, str):
        return outcomes
    outcome, detail = generated_verdict(mutants, outcomes, generate.min_kill_ratio)
    return None if outcome == DETECTED else f"generated mutants {detail}"


def check_sensitivity(scope: ReceiptScope, sensitivity: Sensitivity) -> dict[str, str]:
    """Return each fault's status: ``detected`` or the reason its receipt does not count.

    With a ``generate`` entry, ``GENERATED`` holds the status of the generated mutants.
    """
    keys = [fault.id for fault in sensitivity.faults]
    keys += [GENERATED] if sensitivity.generate is not None else []
    if scope.receipts is None:
        return dict.fromkeys(keys, "no sensitivity receipts were supplied")
    if scope.test is None:
        return dict.fromkeys(
            keys, "the validator result names no test to bind sensitivity receipts to"
        )
    receipts = scope.receipts
    statuses = {
        fault.id: _receipt_problem(scope, fault, receipts) or DETECTED
        for fault in sensitivity.faults
    }
    if sensitivity.generate is not None:
        problem = _generated_problem(scope, sensitivity.generate, receipts)
        statuses[GENERATED] = problem or DETECTED
    return statuses


def tested_by(result: dict[str, object] | None) -> str | None:
    """Return the test a validator result reports, from its ``test`` verification scope."""
    scope = result.get("verification") if result is not None else None
    if isinstance(scope, dict) and scope.get("kind") == "test":
        test = scope.get("test")
        return test if isinstance(test, str) and test else None
    return None
