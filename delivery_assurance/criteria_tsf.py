"""Emit criteria as TSF claims and leaf evaluations, and refresh their policy fingerprints."""

from __future__ import annotations

import json
import os
from decimal import Decimal
from typing import TYPE_CHECKING, Any, Protocol

from delivery_assurance.core import GateError, publish_text, read_json
from delivery_assurance.criteria import (
    CLAIM_PREFIX,
    EVAL_PREFIX,
    GENERATED_BY,
    Config,
    ConfigurationError,
    Report,
    TestSelection,
    criterion_fingerprint,
    item_name,
    select_test,
)

if TYPE_CHECKING:
    from pathlib import Path


class GraphEditor(Protocol):
    """Items and links of an initialized TSF graph."""

    @property
    def workspace(self) -> Path: ...

    def has_graph(self) -> bool: ...

    def item_exists(self, ident: str) -> bool: ...

    def ensure_item(self, ident: str) -> None: ...

    def ensure_link(self, claim: str, leaf: str) -> None: ...


def _frontmatter_generated(path: Path) -> bool:
    try:
        head = path.read_text(encoding="utf-8").split("\n---", 1)[0]
    except OSError:
        return False
    return f"generated-by: {GENERATED_BY}" in head


def verify_generated_destinations(workspace: Path, wanted: dict[str, str]) -> None:
    for name in wanted:
        path = workspace / f"{name}.md"
        if path.exists() and not _frontmatter_generated(path):
            raise ConfigurationError(
                f"{path} exists and was not generated; refusing to overwrite it"
            )


def existing_pytest_leaves(workspace: Path) -> set[str]:
    retained = set()
    for path in workspace.glob(f"{EVAL_PREFIX}-*.md"):
        if not _frontmatter_generated(path):
            continue
        header = path.read_text(encoding="utf-8").split("\n---", 1)[0].splitlines()
        if "    type: pytest_evidence" in header:
            retained.add(path.stem)
    return retained


def emit_tsf(  # noqa: C901, PLR0913
    config: Config,
    report: Report,
    workspace: Path,
    policy: Path | None,
    decision: str,
    *,
    prune: bool = True,
    evidence_type: str = "criterion_evidence",
) -> tuple[list[str], dict[str, str]]:
    """Write one claim and one leaf evaluation per active criterion; return trudag commands to link new ones.

    Only files marked `generated-by: delivery-assurance criteria` are rewritten or removed, so
    claims written by hand (for example through onboard-subsystem-assurance) stay intact.
    """
    policy_data = load_generation_policy(policy) if policy is not None else None
    workspace.mkdir(parents=True, exist_ok=True)
    wanted: dict[str, str] = {}
    fingerprints: dict[str, str] = {}
    commands: list[str] = []
    for ident, criterion in sorted(report.criteria.items()):
        if criterion.pending is not None or criterion.decision is not None:
            continue
        tests = report.tests_for(ident)
        checks = report.checks_for(ident)
        claim, leaf = item_name(CLAIM_PREFIX, ident), item_name(EVAL_PREFIX, ident)
        source = os.path.relpath(config.root / criterion.doc, workspace)
        references = "".join(
            f"    - type: file\n      path: {os.path.relpath(config.root / name, workspace)}\n"
            for name in sorted({link.path for link in tests})
        )
        wanted[claim] = (
            f"---\nnormative: true\ngenerated-by: {GENERATED_BY}\ncriterion: {ident}\n"
            f"references:\n    - type: file\n      path: {source}\n---\n\n{criterion.text}\n"
        )
        test_list = "".join(
            f"            - {json.dumps(link.test)}\n"
            for link in sorted(set(tests), key=lambda link: link.test)
        )
        check_list = "".join(
            f"            - {{id: {json.dumps(c.id)}, kind: {c.kind}, command: {json.dumps(c.command)}, "
            f"lane: {json.dumps(c.lane)}, result: {json.dumps(config.results + '/' + c.id + '.json')}}}\n"
            for c in sorted(checks, key=lambda c: c.id)
        )
        fingerprints[leaf] = criterion_fingerprint(config.root, criterion, tests, checks)
        wanted[leaf] = (
            f"---\nnormative: true\ngenerated-by: {GENERATED_BY}\ncriterion: {ident}\n"
            f"evidence:\n    type: {evidence_type}\n    configuration:\n        id: {leaf}\n"
            f"        criterion: {ident}\n        fingerprint: {fingerprints[leaf]}\n"
            f"        tests:{' []' if not test_list else ''}\n{test_list}"
            f"        checks:{' []' if not check_list else ''}\n{check_list}"
            f"references:{' []' if not references else ''}\n{references}---\n\n"
            f"The linked evidence for {ident} passes on the candidate.\n"
        )
    retained = existing_pytest_leaves(workspace) if prune else set()
    protected_items = retained | {
        CLAIM_PREFIX + leaf.removeprefix(EVAL_PREFIX) for leaf in retained
    }
    for name in protected_items:
        wanted.pop(name, None)
        fingerprints.pop(name, None)
    policy_text = serialize_generation_policy(policy_data, decision, fingerprints, retained)
    verify_generated_destinations(workspace, wanted)
    for name, body in wanted.items():
        path = workspace / f"{name}.md"
        if not path.exists():
            commands.append(f"trudag manage add-item {name}.md")
        publish_text(path, body)
    for ident in sorted(report.criteria):
        if report.criteria[ident].pending is None:
            claim, leaf = item_name(CLAIM_PREFIX, ident), item_name(EVAL_PREFIX, ident)
            if any(c.endswith(f" {leaf}.md") for c in commands):
                commands.append(f"trudag manage create-link {claim} {leaf}")
    if prune:
        for path in sorted(workspace.glob(f"{CLAIM_PREFIX}*.md")):
            if (
                path.stem not in wanted
                and path.stem not in protected_items
                and _frontmatter_generated(path)
            ):
                path.unlink()
                commands.append(f"trudag manage remove-item {path.stem}")
    if policy is not None and policy_text is not None:
        publish_text(policy, policy_text)
    return commands, fingerprints


def generate_test_eval(
    config: Config, report: Report, selection: TestSelection, graph: GraphEditor, decision: str
) -> dict[str, object]:
    selected = select_test(report, selection)
    criterion = selected.criteria[selection.criterion]
    if not graph.has_graph():
        raise ConfigurationError(f"initialize the TruDAG graph in {graph.workspace} first")
    claim = item_name(CLAIM_PREFIX, criterion.id)
    leaf = item_name(EVAL_PREFIX, criterion.id)
    graph.item_exists(claim)
    graph.item_exists(leaf)
    _, fingerprints = emit_tsf(
        config,
        selected,
        graph.workspace,
        None,
        decision,
        prune=False,
        evidence_type="pytest_evidence",
    )
    graph.ensure_item(claim)
    graph.ensure_item(leaf)
    graph.ensure_link(claim, leaf)
    return {
        "version": 1,
        "decisions": {decision: {leaf: fingerprints[leaf]}},
    }


def load_generation_policy(policy: Path) -> dict[str, Any]:
    if not policy.exists():
        return {"version": 1, "decisions": {}}
    try:
        data = read_json(policy, "criteria generation policy", max_bytes=1024 * 1024)
    except GateError as error:
        raise ConfigurationError(str(error)) from error

    if not isinstance(data, dict) or type(data.get("version")) is not int or data["version"] != 1:
        raise ConfigurationError("criteria generation requires a version 1 policy")
    decisions = data.get("decisions", {})
    if not isinstance(decisions, dict) or any(
        not isinstance(entries, dict) for entries in decisions.values()
    ):
        raise ConfigurationError("criteria generation policy requires an object of decision maps")
    return data


def policy_json(value: object, indent: int = 0) -> str:
    """Render parsed JSON while preserving decimal precision in policy metadata."""
    if isinstance(value, Decimal):
        return str(value)
    if isinstance(value, dict) and value:
        rows = [
            f"{json.dumps(key)}: {policy_json(item, indent + 2)}" for key, item in value.items()
        ]
        opening, closing = "{", "}"
    elif isinstance(value, list) and value:
        rows = [policy_json(item, indent + 2) for item in value]
        opening, closing = "[", "]"
    else:
        return json.dumps(value, allow_nan=False)
    padding = " " * (indent + 2)
    return opening + "\n" + padding + (",\n" + padding).join(rows) + "\n" + " " * indent + closing


def serialize_generation_policy(
    data: dict[str, Any] | None, decision: str, fingerprints: dict[str, str], retained: set[str]
) -> str | None:
    """Replace this tool's generated evaluations in one decision; keep every other entry."""
    if data is None:
        return None
    entries = data.setdefault("decisions", {}).setdefault(decision, {})
    for key in [
        key for key in entries if key.startswith(f"{EVAL_PREFIX}-") and key not in retained
    ]:
        del entries[key]
    entries.update(fingerprints)
    data["decisions"][decision] = dict(sorted(entries.items()))
    try:
        return policy_json(data) + "\n"
    except (ValueError, TypeError, RecursionError) as error:
        raise ConfigurationError(f"cannot serialize criteria policy: {error}") from error
