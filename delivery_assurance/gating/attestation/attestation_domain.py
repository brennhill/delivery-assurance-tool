"""The in-toto statement of one gate or systems decision, and the check applied when verifying it.

The statement carries no timestamps, so the same decision on the same inputs yields the same bytes.
Its subject is the candidate when the candidate is a ``sha256:<hex>`` digest; otherwise it is the
run's ``summary.json``, and the predicate's ``candidate`` names the candidate.
"""

import json
from dataclasses import dataclass, field
from typing import Any

from delivery_assurance.platform.documents import CONTRADICTION, FINGERPRINT, INCOMPLETE, matches

STATEMENT_TYPE = "https://in-toto.io/Statement/v1"
PREDICATE_TYPE = "urn:delivery-assurance:decision:v1"
CANDIDATE_SUBJECT = "candidate"
SUMMARY_SUBJECT = "summary.json"


@dataclass(frozen=True)
class AttestedEvaluation:
    id: str
    status: str
    fingerprint: str


@dataclass(frozen=True)
class DecisionRecord:
    """What one decision rested on, as it is attested."""

    decision: str
    candidate: str
    exit_status: int
    tool_version: str
    policy_digest: str | None
    environment: str
    evaluations: tuple[AttestedEvaluation, ...]
    policies: dict[str, str | None] | None = field(default=None)
    """For a systems decision, each selected system's policy digest."""


@dataclass(frozen=True)
class DecisionVerdict:
    status: int
    message: str = ""


def candidate_sha256(candidate: str) -> str | None:
    """Return the hex digest of a ``sha256:<hex>`` candidate, or None for any other identity."""
    return candidate.removeprefix("sha256:") if matches(FINGERPRINT, candidate) else None


def decision_statement(record: DecisionRecord, summary_sha256: str | None) -> dict[str, Any]:
    """Build the statement; ``summary_sha256`` is the subject when the candidate is no digest."""
    digest = candidate_sha256(record.candidate)
    if digest is not None:
        subject = {"name": CANDIDATE_SUBJECT, "digest": {"sha256": digest}}
    elif summary_sha256 is not None:
        subject = {"name": SUMMARY_SUBJECT, "digest": {"sha256": summary_sha256}}
    else:
        raise ValueError("the statement needs the summary digest as its subject")
    predicate: dict[str, Any] = {
        "decision": record.decision,
        "candidate": record.candidate,
        "exit_status": record.exit_status,
        "tool_version": record.tool_version,
        "policy_digest": record.policy_digest,
        "environment": record.environment,
        "evaluations": [
            {"id": item.id, "status": item.status, "fingerprint": item.fingerprint}
            for item in sorted(record.evaluations, key=lambda item: item.id)
        ],
    }
    if record.policies is not None:
        predicate["policies"] = dict(sorted(record.policies.items()))
    return {
        "_type": STATEMENT_TYPE,
        "subject": [subject],
        "predicateType": PREDICATE_TYPE,
        "predicate": predicate,
    }


def render_statement(statement: dict[str, Any]) -> str:
    return json.dumps(statement, indent=2, sort_keys=True) + "\n"


def _subject_problem(statement: dict[str, Any], candidate: str) -> str | None:
    subjects = statement.get("subject")
    if not isinstance(subjects, list) or not subjects:
        return "the statement names no subject"
    digest = candidate_sha256(candidate)
    expected = {"name": CANDIDATE_SUBJECT, "digest": {"sha256": digest}}
    if digest is not None and expected not in subjects:
        return f"the statement's subject is not candidate {candidate}"
    return None


def check_decision_statement(
    statement: object, candidate: str, decision: str | None
) -> DecisionVerdict:
    """Check a verified statement against the expected candidate and decision.

    Exit 0 when it attests a passing decision, 1 when it attests a failing one, and 2 when it is
    not a decision statement for this candidate and decision.
    """
    if (
        not isinstance(statement, dict)
        or statement.get("_type") != STATEMENT_TYPE
        or statement.get("predicateType") != PREDICATE_TYPE
        or not isinstance(statement.get("predicate"), dict)
    ):
        return DecisionVerdict(INCOMPLETE, f"the statement is not a {PREDICATE_TYPE} statement")
    predicate = statement["predicate"]
    problem = _subject_problem(statement, candidate)
    if problem is None and predicate.get("candidate") != candidate:
        problem = f"the statement attests candidate {predicate.get('candidate')!r}"
    if problem is None and decision is not None and predicate.get("decision") != decision:
        problem = f"the statement attests decision {predicate.get('decision')!r}, not {decision!r}"
    if problem is not None:
        return DecisionVerdict(INCOMPLETE, problem)
    exit_status = predicate.get("exit_status")
    if type(exit_status) is not int or exit_status not in (0, CONTRADICTION, INCOMPLETE):
        return DecisionVerdict(INCOMPLETE, "the statement's exit_status is not 0, 1 or 2")
    if exit_status:
        return DecisionVerdict(
            CONTRADICTION, f"the signed decision did not pass (exit_status {exit_status})"
        )
    return DecisionVerdict(0)
