"""Classify policy changes and require a recorded approval for every weakening change.

A change is *strengthening* (more or stricter required evidence), a *refresh* (only digests
changed), or *weakening*. Anything this module does not recognize is weakening, so new policy
shapes ask for review instead of passing quietly. Approvals live in the policy's top-level
``approvals`` list; each one names the exact change it approves:

    {"change": "remove merge/EVAL-001", "approver": "Owner", "date": "2026-12-05",
     "record": "https://example.invalid/review/12"}

When the policy declares top-level ``approvers`` (Sigstore identities), each counted approval must
also name a ``bundle``: a message signature over ``canonical_approval(record)`` by one of them.
The baseline's approvers apply when it declares any, so a change cannot approve itself by
adding a new signer; otherwise the current policy's approvers apply.
"""

import json
from dataclasses import dataclass, field
from decimal import Decimal
from enum import Enum
from pathlib import Path
from typing import Any

from delivery_assurance.evidence.signature.signature_domain import MessageVerifier
from delivery_assurance.gating.policy.policy_domain import (
    DEFAULT_GENERATED_MUTANTS,
    SignerIdentity,
    approver_identities,
)
from delivery_assurance.platform.documents import URL, GateError, valid_date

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


def _fault_ids(entry: Any) -> set[str]:
    return {str(f.get("id")) for f in entry.get("faults", []) if isinstance(f, dict)}


def _diff_faults(diff: PolicyDiff, ident: str, prior: Any, current: Any) -> None:
    faults_before, faults_after = _fault_ids(prior), _fault_ids(current)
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


def _generate_shape(entry: Any) -> tuple[set[str], Decimal | int, int] | None:
    """Return a generate entry's paths, kill ratio and mutant cap, or None for another shape."""
    if not isinstance(entry, dict):
        return None
    paths = entry.get("paths")
    ratio = entry.get("min_kill_ratio")
    limit = entry.get("max_mutants", DEFAULT_GENERATED_MUTANTS)
    if (
        not isinstance(paths, list)
        or not all(isinstance(path, str) for path in paths)
        or not isinstance(ratio, int | Decimal)
        or isinstance(ratio, bool)
        or type(limit) is not int
    ):
        return None
    return set(paths), ratio, limit


def _diff_bound(diff: PolicyDiff, name: str, before: Decimal | int, after: Decimal | int) -> None:
    if after < before:
        diff.add(ChangeKind.WEAKENING, f"lower {name}")
    elif after > before:
        diff.add(ChangeKind.STRENGTHENING, f"raise {name}")


def _diff_generate(diff: PolicyDiff, ident: str, prior: Any, current: Any) -> None:
    before = prior.get("generate") if isinstance(prior, dict) else None
    after = current.get("generate") if isinstance(current, dict) else None
    if before == after:
        return
    if before is None or after is None:
        removed = after is None
        kind = ChangeKind.WEAKENING if removed else ChangeKind.STRENGTHENING
        diff.add(kind, f"{'remove' if removed else 'add'} generate {ident}")
        return
    old, new = _generate_shape(before), _generate_shape(after)
    if old is None or new is None:
        diff.add(ChangeKind.WEAKENING, f"change generate {ident}")
        return
    for path in sorted(old[0] - new[0]):
        diff.add(ChangeKind.WEAKENING, f"remove generate path {ident}/{path}")
    for path in sorted(new[0] - old[0]):
        diff.add(ChangeKind.STRENGTHENING, f"add generate path {ident}/{path}")
    _diff_bound(diff, f"min_kill_ratio {ident}", old[1], new[1])
    _diff_bound(diff, f"max_mutants {ident}", old[2], new[2])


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
        _diff_faults(diff, ident, prior, current)
        _diff_generate(diff, ident, prior, current)


def _diff_approvers(diff: PolicyDiff, before: Any, after: Any) -> None:
    if before == after:
        return
    if before is None:
        diff.add(ChangeKind.STRENGTHENING, "require signed approvals")
    elif after is None:
        diff.add(ChangeKind.WEAKENING, "stop requiring signed approvals")
    else:
        diff.add(ChangeKind.WEAKENING, "change approvers")


def _diff_signing(diff: PolicyDiff, before: Any, after: Any) -> None:
    if before == after:
        return
    if before is None:
        diff.add(ChangeKind.STRENGTHENING, "require signing")
    elif after is None:
        diff.add(ChangeKind.WEAKENING, "stop requiring signing")
    else:
        diff.add(ChangeKind.WEAKENING, "change signing identity")


def _run_count(entries: dict[str, Any], ident: str) -> int | None:
    """Return the effective run count: one without an entry, None for an unknown shape."""
    if ident not in entries:
        return 1
    count = entries[ident]
    return count if type(count) is int else None


def _diff_runs(diff: PolicyDiff, before: Any, after: Any) -> None:
    """Fewer required runs let a flaky test pass more easily; more runs are stricter."""
    if before == after:
        return
    if not isinstance(before, dict | None) or not isinstance(after, dict | None):
        diff.add(ChangeKind.WEAKENING, "change policy runs")
        return
    old, new = before or {}, after or {}
    for ident in sorted(set(old) | set(new)):
        prior, current = _run_count(old, ident), _run_count(new, ident)
        if prior == current:
            continue
        if prior is None or current is None:
            diff.add(ChangeKind.WEAKENING, f"change runs {ident}")
        elif current < prior:
            diff.add(ChangeKind.WEAKENING, f"lower runs {ident}")
        else:
            diff.add(ChangeKind.STRENGTHENING, f"raise runs {ident}")


RUNNER_DIGESTS = frozenset(
    {"python_digest", "configuration_digest", "toolchain_digest", "harness_digest"}
)
PLAN_SCALARS = ("workspace", "policy", "decision")


def _list_changes(
    diff: PolicyDiff, before: object, after: object, dropped: str, added: str
) -> None:
    """Record removed list items as weakening and new ones as strengthening."""
    removed, new = _sets(before, after)
    for item in sorted(map(str, removed)):
        diff.add(ChangeKind.WEAKENING, f"{dropped} {item}")
    for item in sorted(map(str, new)):
        diff.add(ChangeKind.STRENGTHENING, f"{added} {item}")


def _other_keys(
    diff: PolicyDiff, label: str, before: dict[str, Any], after: dict[str, Any], known: set[str]
) -> None:
    for key in sorted((set(before) | set(after)) - known):
        if before.get(key) != after.get(key):
            diff.add(ChangeKind.WEAKENING, f"change {label} {key}")


def _dict(value: object) -> dict[str, Any]:
    return value if isinstance(value, dict) else {}


def _diff_inputs(diff: PolicyDiff, before: dict[str, Any], after: dict[str, Any]) -> None:
    """Narrowing an evaluation's declared inputs lets its checks change without a new digest."""
    if before.get("root", ".") != after.get("root", "."):
        diff.add(ChangeKind.WEAKENING, "change inputs root")
    old, new = _dict(before.get("evaluations")), _dict(after.get("evaluations"))
    for ident in sorted(set(old) - set(new)):
        diff.add(ChangeKind.WEAKENING, f"undeclare inputs {ident}")
    for ident in sorted(set(new) - set(old)):
        diff.add(ChangeKind.STRENGTHENING, f"declare inputs {ident}")
    for ident in sorted(set(old) & set(new)):
        prior, current = _dict(old[ident]), _dict(new[ident])
        for name in sorted(set(prior) | set(current)):
            where = f"inputs {ident}/{name}"
            _list_changes(diff, prior.get(name), current.get(name), f"drop {where}", f"add {where}")
    _other_keys(diff, "inputs", before, after, {"version", "root", "evaluations"})


def _diff_plan(diff: PolicyDiff, before: dict[str, Any], after: dict[str, Any]) -> None:
    """Unmapping paths or dropping dependencies lets changes skip the systems that own them."""
    if bool(before.get("require_coverage")) != bool(after.get("require_coverage")):
        kind = ChangeKind.WEAKENING if before.get("require_coverage") else ChangeKind.STRENGTHENING
        verb = "stop requiring" if kind is ChangeKind.WEAKENING else "require"
        diff.add(kind, f"{verb} plan coverage")
    _list_changes(
        diff,
        before.get("global_paths"),
        after.get("global_paths"),
        "drop plan global path",
        "add plan global path",
    )
    old, new = _dict(before.get("systems")), _dict(after.get("systems"))
    for name in sorted(set(old) - set(new)):
        diff.add(ChangeKind.WEAKENING, f"remove system {name}")
    for name in sorted(set(new) - set(old)):
        diff.add(ChangeKind.STRENGTHENING, f"add system {name}")
    for name in sorted(set(old) & set(new)):
        prior, current = _dict(old[name]), _dict(new[name])
        _list_changes(
            diff, prior.get("paths"), current.get("paths"), f"unmap {name} path", f"map {name} path"
        )
        _list_changes(
            diff,
            prior.get("depends_on"),
            current.get("depends_on"),
            f"drop {name} dependency",
            f"add {name} dependency",
        )
        for key in PLAN_SCALARS:
            if prior.get(key) != current.get(key):
                diff.add(ChangeKind.WEAKENING, f"change system {name} {key}")
        if prior.get("inputs") != current.get("inputs"):
            kind = ChangeKind.STRENGTHENING if "inputs" not in prior else ChangeKind.WEAKENING
            diff.add(kind, f"change system {name} inputs")
        _other_keys(
            diff,
            f"system {name}",
            prior,
            current,
            {"paths", "depends_on", "inputs", *PLAN_SCALARS},
        )
    _other_keys(
        diff, "plan", before, after, {"version", "systems", "global_paths", "require_coverage"}
    )


def _diff_runner(diff: PolicyDiff, before: dict[str, Any], after: dict[str, Any]) -> None:
    """Narrowing the approved harness lets unreviewed fixtures and helpers change."""
    _list_changes(
        diff,
        before.get("harness_inputs"),
        after.get("harness_inputs"),
        "drop runner harness input",
        "add runner harness input",
    )
    for key in sorted(RUNNER_DIGESTS):
        if before.get(key) != after.get(key):
            diff.add(ChangeKind.REFRESH, f"refresh runner {key}")
    _other_keys(diff, "runner", before, after, {"harness_inputs", *RUNNER_DIGESTS})


COMPANIONS = {"inputs": _diff_inputs, "plan": _diff_plan, "runner": _diff_runner}
"""Trusted files beside the policy whose loosening also needs approval."""


APPROVAL_FIELDS = frozenset({"change", "approver", "date", "record"})


def canonical_approval(record: dict[str, Any]) -> bytes:
    """Return the bytes an approver signs: the record without ``bundle``, sorted and compact."""
    fields = {key: value for key, value in record.items() if key != "bundle"}
    return json.dumps(fields, sort_keys=True, separators=(",", ":")).encode("utf-8")


@dataclass(frozen=True)
class ApprovalSigning:
    """The identities whose signature an approval needs, and the verifier that checks it."""

    signers: tuple[SignerIdentity, ...]
    verifier: MessageVerifier | None

    def problem(self, record: dict[str, Any], base_dir: Path) -> str | None:
        bundle = record.get("bundle")
        if bundle is None:
            return "is unsigned, the policy requires a bundle signed by a declared approver"
        path = base_dir / bundle
        if not path.is_file():
            return f"bundle {bundle} not found"
        if self.verifier is None:
            raise GateError("approvals must be signed but no signature verifier is available")
        problem = self.verifier.verify_message(canonical_approval(record), path, self.signers)
        return None if problem is None else f"signature: {problem}"


def _is_malformed_approval(record: object) -> bool:
    return (
        not isinstance(record, dict)
        or not APPROVAL_FIELDS <= set(record) <= APPROVAL_FIELDS | {"bundle"}
        or not all(isinstance(value, str) and value.strip() for value in record.values())
        or not valid_date(record["date"])
    )


def _approvals(
    policy: dict[str, Any],
    base_dir: Path,
    diff: PolicyDiff,
    baseline: object,
    signing: ApprovalSigning | None,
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
        if _is_malformed_approval(record):
            diff.invalid_approvals.append(
                f"approval {index} needs change, approver, YYYY-MM-DD date and record"
            )
            continue
        if not URL.match(record["record"]) and not (base_dir / record["record"]).is_file():
            diff.invalid_approvals.append(f"approval {index} record {record['record']} not found")
            continue
        if record in previous:
            continue
        problem = None if signing is None else signing.problem(record, base_dir)
        if problem is not None:
            diff.invalid_approvals.append(f"approval {index} ({record['change']}) {problem}")
            continue
        approved.add(record["change"])
    return approved


def _diff_companions(diff: PolicyDiff, companions: dict[str, tuple[object, object]]) -> None:
    for kind, (old, new) in sorted(companions.items()):
        if not isinstance(old, dict) or not isinstance(new, dict):
            raise GateError(f"the {kind} file and its baseline must be JSON objects")
        if old:
            COMPANIONS[kind](diff, old, new)


def _require_decision_maps(policy: dict[str, Any]) -> None:
    decisions = policy.get("decisions", {})
    if not isinstance(decisions, dict) or not all(
        isinstance(entries, dict) for entries in decisions.values()
    ):
        raise GateError("policy decisions must map decision names to evaluations")


def _diff_other_keys(diff: PolicyDiff, before: dict[str, Any], after: dict[str, Any]) -> None:
    """Treat any change to a top-level key this module does not classify as weakening."""
    handled = {"version", "decisions", "sensitivity", "signing", "approvers", "runs"} | IGNORED_KEYS
    for key in sorted((set(before) | set(after)) - handled):
        if before and before.get(key) != after.get(key):
            diff.add(ChangeKind.WEAKENING, f"change policy {key}")


def diff_policies(
    before: object,
    after: object,
    base_dir: Path,
    companions: dict[str, tuple[object, object]] | None = None,
    approvals_verifier: MessageVerifier | None = None,
) -> PolicyDiff:
    """Classify every change from ``before`` (an empty dict for a new policy) to ``after``.

    ``companions`` maps ``inputs``, ``plan`` or ``runner`` to that file's baseline and current
    content; a missing baseline is an empty dict, so a new file is all strengthening.
    ``approvals_verifier`` checks approval signatures when either policy declares approvers.
    """
    if not isinstance(after, dict):
        raise GateError("the current policy must be a JSON object")
    if not isinstance(before, dict):
        raise GateError("the baseline policy must be a JSON object")
    diff = PolicyDiff()
    if before and before.get("version") != after.get("version"):
        diff.add(ChangeKind.WEAKENING, "change policy version")
    for side in (before, after):
        _require_decision_maps(side)
    _diff_decisions(diff, before, after)
    _diff_sensitivity(diff, before.get("sensitivity"), after.get("sensitivity"))
    _diff_signing(diff, before.get("signing"), after.get("signing"))
    _diff_approvers(diff, before.get("approvers"), after.get("approvers"))
    _diff_runs(diff, before.get("runs"), after.get("runs"))
    _diff_other_keys(diff, before, after)
    _diff_companions(diff, companions or {})
    baseline_signers, current_signers = approver_identities(before), approver_identities(after)
    signers = current_signers if baseline_signers is None else baseline_signers
    signing = None if signers is None else ApprovalSigning(signers, approvals_verifier)
    approved = _approvals(after, base_dir, diff, before.get("approvals"), signing)
    diff.unapproved = [
        item.change
        for item in diff.changes
        if item.kind is ChangeKind.WEAKENING and item.change not in approved
    ]
    return diff
