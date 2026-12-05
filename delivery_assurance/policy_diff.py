"""Classify policy changes and require a recorded approval for every weakening change.

A change is *strengthening* (more or stricter required evidence), a *refresh* (only digests
changed), or *weakening*. Anything this module does not recognize is weakening, so new policy
shapes ask for review instead of passing quietly. Approvals live in the policy's top-level
``approvals`` list; each one names the exact change it approves:

    {"change": "remove merge/EVAL-001", "approver": "Owner", "date": "2026-12-05",
     "record": "https://example.invalid/review/12"}
"""

from dataclasses import dataclass, field
from enum import Enum
from pathlib import Path
from typing import Any

from delivery_assurance.core import URL, GateError, valid_date

IGNORED_KEYS = frozenset({"approvals"})
DIGEST_FIELDS = frozenset({"configuration", "evaluation"})
REFERENCE_FIELDS = ("property", "subject", "verifier")
SENSITIVITY_RANK = {None: 0, "advisory": 1, "required": 2}


class ChangeKind(Enum):
    STRENGTHENING = "strengthening"
    REFRESH = "refresh"
    WEAKENING = "weakening"


@dataclass(frozen=True)
class PolicyChange:
    kind: ChangeKind
    change: str


@dataclass
class PolicyDiff:
    changes: list[PolicyChange] = field(default_factory=list)
    unapproved: list[str] = field(default_factory=list)
    invalid_approvals: list[str] = field(default_factory=list)

    def add(self, kind: ChangeKind, change: str) -> None:
        self.changes.append(PolicyChange(kind, change))


def _sets(before: object, after: object) -> tuple[set[Any], set[Any]]:
    old = set(before) if isinstance(before, list) else set()
    new = set(after) if isinstance(after, list) else set()
    return old - new, new - old


def _diff_verification(diff: PolicyDiff, where: str, before: Any, after: Any) -> None:
    if before == after:
        return
    if before is None:
        diff.add(ChangeKind.STRENGTHENING, f"add {where} verification")
        return
    if after is None:
        diff.add(ChangeKind.WEAKENING, f"remove {where} verification")
        return
    kind = before.get("kind") if isinstance(before, dict) else None
    if not isinstance(after, dict) or after.get("kind") != kind:
        diff.add(ChangeKind.WEAKENING, f"change {where} verification kind")
        return
    if kind == "bounded-model":
        _diff_bounds(diff, where, before.get("bounds", {}), after.get("bounds", {}))
    elif kind == "implementation-proof":
        _diff_proof(diff, where, before, after)
    else:
        diff.add(ChangeKind.WEAKENING, f"change {where} verification")


def _diff_bounds(diff: PolicyDiff, where: str, old: dict[str, int], new: dict[str, int]) -> None:
    for name in sorted(set(old) | set(new)):
        if name not in new or (name in old and new[name] < old[name]):
            diff.add(ChangeKind.WEAKENING, f"narrow {where} bound {name}")
        elif name not in old or new[name] > old[name]:
            diff.add(ChangeKind.STRENGTHENING, f"widen {where} bound {name}")


def _diff_proof(
    diff: PolicyDiff, where: str, before: dict[str, Any], after: dict[str, Any]
) -> None:
    dropped, added = _sets(before.get("obligations"), after.get("obligations"))
    accepted, retired = _sets(after.get("assumptions"), before.get("assumptions"))
    for name in sorted(dropped):
        diff.add(ChangeKind.WEAKENING, f"drop {where} proof obligation {name}")
    for name in sorted(added):
        diff.add(ChangeKind.STRENGTHENING, f"add {where} proof obligation {name}")
    for name in sorted(accepted):
        diff.add(ChangeKind.WEAKENING, f"accept {where} proof assumption {name}")
    for name in sorted(retired):
        diff.add(ChangeKind.STRENGTHENING, f"retire {where} proof assumption {name}")


def _diff_obligation(diff: PolicyDiff, where: str, before: Any, after: Any) -> None:
    if not isinstance(before, dict) or not isinstance(after, dict):
        diff.add(ChangeKind.WEAKENING, f"change {where}")
        return
    known = DIGEST_FIELDS | set(REFERENCE_FIELDS) | {"assumptions", "verification"}
    for name in sorted((set(before) | set(after)) - known):
        if before.get(name) != after.get(name):
            diff.add(ChangeKind.WEAKENING, f"change {where} {name}")
    for name in REFERENCE_FIELDS:
        if before.get(name) != after.get(name):
            diff.add(ChangeKind.WEAKENING, f"change {where} {name}")
    if any(before.get(name) != after.get(name) for name in DIGEST_FIELDS):
        diff.add(ChangeKind.REFRESH, f"refresh {where}")
    retired, accepted = _sets(before.get("assumptions"), after.get("assumptions"))
    for name in sorted(accepted):
        diff.add(ChangeKind.WEAKENING, f"accept {where} assumption {name}")
    for name in sorted(retired):
        diff.add(ChangeKind.STRENGTHENING, f"retire {where} assumption {name}")
    if not accepted and not retired and before.get("assumptions") != after.get("assumptions"):
        diff.add(ChangeKind.REFRESH, f"reorder {where} assumptions")
    _diff_verification(diff, where, before.get("verification"), after.get("verification"))


def _diff_decisions(diff: PolicyDiff, before: dict[str, Any], after: dict[str, Any]) -> None:
    old, new = before.get("decisions", {}), after.get("decisions", {})
    for decision in sorted(set(old) - set(new)):
        diff.add(ChangeKind.WEAKENING, f"remove decision {decision}")
    for decision in sorted(set(new) - set(old)):
        diff.add(ChangeKind.STRENGTHENING, f"add decision {decision}")
    for decision in sorted(set(old) & set(new)):
        entries_before, entries_after = old[decision], new[decision]
        for ident in sorted(set(entries_before) - set(entries_after)):
            diff.add(ChangeKind.WEAKENING, f"remove {decision}/{ident}")
        for ident in sorted(set(entries_after) - set(entries_before)):
            diff.add(ChangeKind.STRENGTHENING, f"add {decision}/{ident}")
        for ident in sorted(set(entries_before) & set(entries_after)):
            prior, current = entries_before[ident], entries_after[ident]
            if prior == current:
                continue
            where = f"{decision}/{ident}"
            if isinstance(prior, str) and isinstance(current, str):
                diff.add(ChangeKind.REFRESH, f"refresh {where}")
            elif isinstance(prior, dict) and isinstance(current, dict):
                _diff_obligation(diff, where, prior, current)
            else:
                diff.add(ChangeKind.WEAKENING, f"change {where}")


def _level(entry: Any) -> str | None:
    """Return the effective level: required when omitted, None without an entry."""
    return entry.get("level", "required") if isinstance(entry, dict) and entry else None


def _diff_sensitivity(diff: PolicyDiff, before: Any, after: Any) -> None:
    old = before if isinstance(before, dict) else {}
    new = after if isinstance(after, dict) else {}
    for ident in sorted(set(old) | set(new)):
        prior, current = old.get(ident) or {}, new.get(ident) or {}
        rank_before = SENSITIVITY_RANK.get(_level(prior), -1)
        rank_after = SENSITIVITY_RANK.get(_level(current), -1)
        if rank_after < rank_before:
            diff.add(ChangeKind.WEAKENING, f"lower sensitivity {ident}")
        elif rank_after > rank_before:
            diff.add(ChangeKind.STRENGTHENING, f"raise sensitivity {ident}")
        faults_before = {str(f.get("id")) for f in prior.get("faults", []) if isinstance(f, dict)}
        faults_after = {str(f.get("id")) for f in current.get("faults", []) if isinstance(f, dict)}
        for fault in sorted(faults_before - faults_after):
            diff.add(ChangeKind.WEAKENING, f"remove fault {ident}/{fault}")
        for fault in sorted(faults_after - faults_before):
            diff.add(ChangeKind.STRENGTHENING, f"add fault {ident}/{fault}")
        kept = faults_before & faults_after
        if any(
            next(f for f in prior["faults"] if str(f.get("id")) == fault)
            != next(f for f in current["faults"] if str(f.get("id")) == fault)
            for fault in kept
        ):
            diff.add(ChangeKind.WEAKENING, f"change faults {ident}")


def _diff_signing(diff: PolicyDiff, before: Any, after: Any) -> None:
    if before == after:
        return
    if before is None:
        diff.add(ChangeKind.STRENGTHENING, "require signing")
    elif after is None:
        diff.add(ChangeKind.WEAKENING, "stop requiring signing")
    else:
        diff.add(ChangeKind.WEAKENING, "change signing identity")


def _approvals(
    policy: dict[str, Any], base_dir: Path, diff: PolicyDiff, baseline: object
) -> set[str]:
    """Return the changes approved by records added since the baseline.

    A record already present at the baseline approved an earlier change; counting it again
    would let the same removal be repeated without a new review.
    """
    approved: set[str] = set()
    previous = baseline if isinstance(baseline, list) else []
    records = policy.get("approvals", [])
    if not isinstance(records, list):
        diff.invalid_approvals.append("approvals must be a list")
        return approved
    for index, record in enumerate(records):
        if (
            not isinstance(record, dict)
            or set(record) != {"change", "approver", "date", "record"}
            or not all(isinstance(value, str) and value.strip() for value in record.values())
            or not valid_date(record["date"])
        ):
            diff.invalid_approvals.append(
                f"approval {index} needs change, approver, YYYY-MM-DD date and record"
            )
            continue
        if not URL.match(record["record"]) and not (base_dir / record["record"]).is_file():
            diff.invalid_approvals.append(f"approval {index} record {record['record']} not found")
            continue
        if record not in previous:
            approved.add(record["change"])
    return approved


def diff_policies(before: object, after: object, base_dir: Path) -> PolicyDiff:
    """Classify every change from ``before`` (an empty dict for a new policy) to ``after``."""
    if not isinstance(after, dict):
        raise GateError("the current policy must be a JSON object")
    if not isinstance(before, dict):
        raise GateError("the baseline policy must be a JSON object")
    diff = PolicyDiff()
    if before and before.get("version") != after.get("version"):
        diff.add(ChangeKind.WEAKENING, "change policy version")
    for side in (before, after):
        decisions = side.get("decisions", {})
        if not isinstance(decisions, dict) or not all(
            isinstance(entries, dict) for entries in decisions.values()
        ):
            raise GateError("policy decisions must map decision names to evaluations")
    _diff_decisions(diff, before, after)
    _diff_sensitivity(diff, before.get("sensitivity"), after.get("sensitivity"))
    _diff_signing(diff, before.get("signing"), after.get("signing"))
    handled = {"version", "decisions", "sensitivity", "signing"} | IGNORED_KEYS
    for key in sorted((set(before) | set(after)) - handled):
        if before and before.get(key) != after.get(key):
            diff.add(ChangeKind.WEAKENING, f"change policy {key}")
    approved = _approvals(after, base_dir, diff, before.get("approvals"))
    diff.unapproved = [
        item.change
        for item in diff.changes
        if item.kind is ChangeKind.WEAKENING and item.change not in approved
    ]
    return diff
