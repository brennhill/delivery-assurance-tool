"""Write a reviewer summary of what a gate run checked, beside its logs.

Terminal output stays limited to failures; the summary also lists passing evaluations and their
evidence so an approver can see what the decision rested on.
"""

import json
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any

from delivery_assurance.platform.documents import CONTRADICTION, INCOMPLETE, publish_text

RESULT_NAMES = {0: "pass", CONTRADICTION: "contradiction", INCOMPLETE: "incomplete"}


@dataclass(frozen=True)
class EvaluationRecord:
    id: str
    result: str
    evidence: str | None
    fingerprint: str
    message: str = ""
    property: str | None = None
    verification: object = None
    sensitivity: dict[str, str] | None = None
    """Each declared fault's status: ``detected`` or why its receipt does not count."""
    evidence_digest: str | None = None


def decision_result(status: int) -> str:
    return RESULT_NAMES.get(status, "incomplete")


def _cell(value: object) -> str:
    text = "" if value is None else str(value)
    return text.replace("|", "\\|").replace("\n", " ")


def _note(item: dict[str, Any]) -> str:
    note = str(item.get("message") or item.get("property") or "")
    faults = item.get("sensitivity")
    if faults:
        detected = sum(status == "detected" for status in faults.values())
        note = f"{note}; " if note else ""
        note += f"faults detected {detected}/{len(faults)}"
    return note


def _evaluation_table(evaluations: list[dict[str, Any]]) -> list[str]:
    if not evaluations:
        return ["No required evaluation was checked."]
    rows = ["| Evaluation | Result | Evidence | Note |", "| --- | --- | --- | --- |"]
    rows.extend(
        f"| {_cell(item['id'])} | {_cell(item['result'])} | {_cell(item['evidence'])} "
        f"| {_cell(_note(item))} |"
        for item in evaluations
    )
    return rows


def render_markdown(summary: dict[str, Any]) -> str:
    lines = [
        f"# Delivery assurance: {summary['decision']} — {str(summary['result']).upper()}",
        "",
        f"- Candidate: `{summary['candidate']}`",
        f"- Environment: `{summary['environment']}`",
    ]
    if summary.get("policy"):
        lines.append(f"- Policy: `{summary['policy']}`")
    if summary.get("reason"):
        lines.append(f"- Selection: {summary['reason']}")
    lines += [f"- Decision incomplete: {problem}" for problem in summary.get("decision_errors", [])]
    systems = summary.get("systems")
    if isinstance(systems, dict):
        for name, system in systems.items():
            lines += ["", f"## {name} — {str(system['result']).upper()}", ""]
            lines += [f"- Decision incomplete: {p}" for p in system.get("decision_errors", [])]
            lines += _evaluation_table(system["evaluations"])
    else:
        lines += ["", *_evaluation_table(summary.get("evaluations", []))]
    coverage = summary.get("coverage")
    if isinstance(coverage, dict) and any(coverage.values()):
        lines += ["", "## Coverage gaps", ""]
        lines += [f"- No owning system: `{path}`" for path in coverage.get("unowned", [])]
        for name, paths in coverage.get("uncovered", {}).items():
            lines += [f"- {name}: `{path}` is outside every declared input" for path in paths]
        lines += [
            f"- {name}: no inputs manifest, coverage unknown"
            for name in coverage.get("unassessed", [])
        ]
    return "\n".join(lines) + "\n"


def write_summary(directory: Path, summary: dict[str, Any]) -> None:
    publish_text(directory / "summary.json", json.dumps(summary, indent=2, default=str) + "\n")
    publish_text(directory / "summary.md", render_markdown(summary))


def records_as_json(records: list[EvaluationRecord]) -> list[dict[str, object]]:
    rows = [asdict(record) for record in records]
    for row in rows:
        if row["evidence_digest"] is None:
            del row["evidence_digest"]
    return rows
