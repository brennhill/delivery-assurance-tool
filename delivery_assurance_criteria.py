"""Link requirement criteria to the tests that prove them, and emit them as TSF claims.

A requirement document (for example `docs/goals/notifications.md`) lists its success criteria
under one heading. Each top-level list item there starts with a stable ID, by default
`**[notifications.SC3]**`, whose prefix is the document's slug. Tests link to criteria with a
pytest marker `@pytest.mark.criterion("notifications.SC3")`, a docstring line
`Criterion: notifications.SC3`, or a JS/TS comment `// criterion: notifications.SC3`.

A criterion can instead be proved by a named check (a gate, smoke check or CI check) declared in
an evidence manifest (default `assurance/evidence.yaml`), or settled by a recorded human decision:
`**[schema.SC6]** (decision: Brenn, 2026-11-28, https://github.com/org/repo/pull/12)`.

The scan is static: no subprocesses, no imports of the scanned code and no dependencies.
"""

from __future__ import annotations

import argparse
import ast
import fnmatch
import hashlib
import json
import os
import re
import subprocess
import sys
from dataclasses import dataclass, field
from decimal import Decimal
from pathlib import Path
from typing import Any

from delivery_assurance import GateError, publish_text, read_json

DEFAULT_DOCS = ("docs/goals/*.md",)
DEFAULT_EXCLUDE = ("**/README.md", "**/node_modules/**", "**/.venv/**", "**/.git/**")
DEFAULT_TESTS = (
    "**/test_*.py",
    "**/*_test.py",
    "**/*.test.ts",
    "**/*.test.tsx",
    "**/*.test.js",
    "**/*.test.jsx",
    "**/*.test.mjs",
    "**/*.spec.ts",
    "**/*.spec.tsx",
    "**/*.spec.js",
    "**/*.spec.jsx",
    "**/*.spec.mjs",
)
DEFAULT_SECTION = "Success criteria"
DEFAULT_ID_PATTERN = r"\*\*\[(?P<id>(?P<slug>[a-z0-9][a-z0-9-]*)\.SC(?P<number>[1-9][0-9]*))\]\*\*"
DEFAULT_LOCK = "criteria.lock.json"
DEFAULT_EVIDENCE = "assurance/evidence.yaml"
DEFAULT_RESULTS = "assurance/results"
CHECK_KINDS = ("gate", "smoke", "ci-check")
CHECK_FIELDS = ("id", "kind", "command", "lane", "proves")
GENERATED_BY = "delivery-assurance criteria"
CLAIM_PREFIX = "CRIT"
EVAL_PREFIX = "CRITEVAL"

_HEADING = re.compile(r"^(?P<level>#{1,6})\s+(?P<title>.+?)\s*#*\s*$")
_ITEM = re.compile(r"^(?:[-*+]|\d+[.)])\s+(?P<body>.*)$")
_PENDING = re.compile(r"^\s*\(pending(?::\s*(?P<reason>[^)]*))?\)")
_DECISION = re.compile(r"^\s*\(decision(?::\s*(?P<body>[^)]*))?\)")
_DATE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
_URL = re.compile(r"^https?://\S+$")
_ANY_ID = r"[A-Za-z0-9][A-Za-z0-9_.-]*[0-9]"
_MARKER = re.compile(r"\bmark\.criterion\(\s*(?P<args>[^)]*)\)")
_DOCSTRING = re.compile(r"^\s*(?:#\s*)?Criterion:\s*(?P<ids>.+)$")
_COMMENT = re.compile(r"//\s*criterion:\s*(?P<ids>.+)$", re.IGNORECASE)
_QUOTED = re.compile(r"[\"']([^\"']+)[\"']")
_PY_DEF = re.compile(r"^\s*(?:async\s+)?(?:def|class)\s+(?P<name>\w+)")
_JS_TEST = re.compile(r"\b(?:it|test)\s*\(\s*[\"'`](?P<name>[^\"'`]+)")


class ConfigurationError(Exception):
    """Invalid configuration or unreadable input: exit 2."""


@dataclass
class Criterion:
    id: str
    doc: str
    line: int
    text: str
    pending: str | None = None  # None: active; otherwise the reason it is pending
    decision: dict[str, str] | None = None  # approver, date and record of a settling human decision

    @property
    def digest(self) -> str:
        normal = " ".join(self.text.split())
        return "sha256:" + hashlib.sha256(normal.encode()).hexdigest()


@dataclass(frozen=True)
class Link:
    id: str
    path: str
    line: int
    test: str  # `path::name` when a test name is found, otherwise `path`


@dataclass(frozen=True)
class Check:
    """A named check declared in the evidence manifest; its recorded result is the evidence."""

    id: str
    kind: str
    command: str
    lane: str
    proves: tuple[str, ...]
    line: int

    def declaration(self) -> dict[str, object]:
        return {"id": self.id, "kind": self.kind, "command": self.command, "lane": self.lane}


@dataclass
class Report:
    criteria: dict[str, Criterion] = field(default_factory=dict)
    links: list[Link] = field(default_factory=list)
    checks: dict[str, Check] = field(default_factory=dict)
    findings: list[tuple[str, str, str, str]] = field(default_factory=list)  # path, code, id, text

    def add(self, path: str, code: str, ident: str, text: str) -> None:
        self.findings.append((path, code, ident, text))

    def tests_for(self, ident: str) -> list[Link]:
        return [link for link in self.links if link.id == ident]

    def checks_for(self, ident: str) -> list[Check]:
        return [check for check in self.checks.values() if ident in check.proves]


@dataclass
class Config:
    root: Path
    docs: tuple[str, ...] = DEFAULT_DOCS
    exclude: tuple[str, ...] = DEFAULT_EXCLUDE
    tests: tuple[str, ...] = DEFAULT_TESTS
    section: str = DEFAULT_SECTION
    id_pattern: str = DEFAULT_ID_PATTERN
    lock: str | None = DEFAULT_LOCK
    evidence: str = DEFAULT_EVIDENCE
    results: str = DEFAULT_RESULTS

    def __post_init__(self) -> None:
        try:
            self.compiled = re.compile(self.id_pattern)
        except re.error as error:
            raise ConfigurationError(f"invalid id_pattern: {error}") from error
        if "id" not in self.compiled.groupindex:
            raise ConfigurationError("id_pattern needs a named group `id`")


def matches(path: str, patterns: tuple[str, ...]) -> bool:
    for pattern in patterns:
        if fnmatch.fnmatch(path, pattern):
            return True
        if pattern.startswith("**/") and fnmatch.fnmatch(path, pattern[3:]):
            return True
    return False


def walk(config: Config) -> tuple[list[str], list[str]]:
    """Repository-relative goal documents and test files, sorted."""
    docs: list[str] = []
    tests: list[str] = []
    skipped = {".git", "node_modules", ".venv", "__pycache__", "dist", "build"}
    for directory, names, files in os.walk(config.root):
        names[:] = sorted(name for name in names if name not in skipped)
        base = Path(directory).relative_to(config.root).as_posix()
        for name in files:
            relative = name if base == "." else f"{base}/{name}"
            if matches(relative, config.exclude):
                continue
            if matches(relative, config.docs):
                docs.append(relative)
            elif matches(relative, config.tests):
                tests.append(relative)
    return sorted(docs), sorted(tests)


def slug(path: str) -> str:
    return Path(path).stem.lower()


def read(config: Config, relative: str) -> str:
    try:
        return (config.root / relative).read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError) as error:
        raise ConfigurationError(f"cannot read {relative}: {error}") from error


def parse_doc(config: Config, relative: str, report: Report) -> None:  # noqa: C901, PLR0912, PLR0915
    lines = read(config, relative).splitlines()
    level = 0
    item: tuple[int, list[str]] | None = None
    entries: list[tuple[int, list[str]]] = []
    for number, line in enumerate(lines, start=1):
        heading = _HEADING.match(line)
        if heading:
            depth = len(heading.group("level"))
            if level and depth <= level:
                break
            if heading.group("title").strip().lower() == config.section.lower():
                level = depth
            continue
        if not level:
            continue
        top = _ITEM.match(line)
        if top:
            item = (number, [top.group("body")])
            entries.append(item)
        elif not line.strip() or (line[:1].isspace() and _ITEM.match(line.strip())):
            continue  # blank lines and nested list items do not end or extend a criterion
        elif item is not None and line[:1].isspace():
            item[1].append(line.strip())
        else:
            item = None
    for number, body in entries:
        text = " ".join(body)
        found = config.compiled.match(text)
        if not found:
            report.add(
                relative, "missing-id", "-", f"line {number}: criterion has no id: {text[:70]}"
            )
            continue
        ident = found.group("id")
        prefix = found.groupdict().get("slug")
        if prefix is not None and prefix != slug(relative):
            report.add(
                relative,
                "wrong-prefix",
                ident,
                f"line {number}: id prefix must be `{slug(relative)}`",
            )
        rest = text[found.end() :]
        pending = None
        status = _PENDING.match(rest)
        if status:
            pending = (status.group("reason") or "").strip()
            if not pending:
                report.add(
                    relative,
                    "pending-without-reason",
                    ident,
                    f"line {number}: write (pending: <reason>)",
                )
                pending = "(no reason)"
            rest = rest[status.end() :]
        decision = None
        settled = _DECISION.match(rest)
        if settled:
            decision = parse_decision(
                config, relative, number, ident, settled.group("body") or "", report
            )
            rest = rest[settled.end() :]
        if ident in report.criteria:
            other = report.criteria[ident]
            report.add(
                relative,
                "duplicate-id",
                ident,
                f"line {number}: also {other.doc} line {other.line}",
            )
            continue
        report.criteria[ident] = Criterion(ident, relative, number, rest.strip(), pending, decision)


def parse_decision(  # noqa: PLR0913, PLR0917
    config: Config, relative: str, number: int, ident: str, body: str, report: Report
) -> dict[str, str]:
    """`approver, YYYY-MM-DD, record`: the record is a URL or a repository file that must exist."""
    parts = [part.strip() for part in body.split(",")]
    decision_fields = 3
    if len(parts) != decision_fields or not all(parts) or not _DATE.match(parts[1]):
        report.add(
            relative,
            "decision-incomplete",
            ident,
            f"line {number}: write (decision: <approver>, <YYYY-MM-DD>, <PR URL or decision doc>)",
        )
        return {"approver": body, "date": "", "record": ""}
    approver, date, record = parts
    if not _URL.match(record) and not (config.root / record).is_file():
        report.add(
            relative, "decision-record-missing", ident, f"line {number}: no record at {record}"
        )
    return {"approver": approver, "date": date, "record": record}


def _ids(text: str) -> list[str]:
    return [
        part
        for part in re.split(r"[\s,]+", text.strip().strip("\"'"))
        if re.fullmatch(_ANY_ID, part)
    ]


def python_test_names(source: str) -> dict[int, str]:
    try:
        module = ast.parse(source)
    except SyntaxError:
        return {}
    names: dict[int, str] = {}
    pending = [(node, "") for node in module.body]
    while pending:
        node, prefix = pending.pop()
        if isinstance(node, ast.ClassDef):
            pending.extend((child, f"{prefix}{node.name}::") for child in node.body)
        elif isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            names[node.lineno] = f"{prefix}{node.name}"
    return names


def parse_test(config: Config, relative: str, report: Report) -> None:
    source = read(config, relative)
    lines = source.splitlines()
    python = relative.endswith(".py")
    qualified = python_test_names(source) if python else {}
    last_def: str | None = None
    for index, line in enumerate(lines):
        found: list[str] = []
        name: str | None = None
        if python:
            definition = _PY_DEF.match(line)
            if definition:
                last_def = qualified.get(index + 1, definition.group("name"))
            marker = _MARKER.search(line)
            if marker:
                found = _QUOTED.findall(marker.group("args"))
                name = next(
                    (
                        qualified.get(next_index + 1, match.group("name"))
                        for next_index in range(index + 1, min(index + 12, len(lines)))
                        if (match := _PY_DEF.match(lines[next_index]))
                    ),
                    None,
                )
            else:
                tag = _DOCSTRING.match(line)
                if tag:
                    found = _ids(tag.group("ids"))
                    name = last_def
        else:
            tag = _COMMENT.search(line)
            if tag:
                found = _ids(tag.group("ids"))
                name = next(
                    (m.group("name") for m in map(_JS_TEST.search, lines[index : index + 6]) if m),
                    None,
                )
        for ident in found:
            test = f"{relative}::{name}" if name else relative
            report.links.append(Link(ident, relative, index + 1, test))


def _scalar(text: str) -> object:
    text = text.strip()
    if text.startswith("[") and text.endswith("]"):
        return [_scalar(item) for item in text[1:-1].split(",") if item.strip()]
    quote_pair_length = 2
    if len(text) >= quote_pair_length and text[0] == text[-1] and text[0] in "\"'":
        return text[1:-1]
    return int(text) if text.isdigit() else text


def parse_manifest(text: str) -> tuple[dict[str, object], list[tuple[int, dict[str, object]]]]:  # noqa: C901, PLR0912
    """Parse JSON or the small YAML subset documented in the README.

    Top-level `key: value` pairs, and a `checks:` list of mappings whose values are scalars,
    inline lists `[a, b]` or block lists of scalars. Returns the top level and (line, check) pairs.
    """
    if text.lstrip().startswith("{"):
        data = json.loads(text)
        if not isinstance(data, dict):
            raise ValueError("the manifest must be an object")
        json_checks = data.get("checks", [])
        if not isinstance(json_checks, list) or not all(isinstance(c, dict) for c in json_checks):
            raise ValueError("checks must be a list of objects")
        return data, [(0, c) for c in json_checks]
    top: dict[str, object] = {}
    checks: list[tuple[int, dict[str, object]]] = []
    current: dict[str, object] | None = None
    open_list: list[object] | None = None
    in_checks = False
    for number, raw in enumerate(text.splitlines(), start=1):
        line = raw.split(" #", 1)[0].rstrip() if not raw.lstrip().startswith("#") else ""
        if not line.strip():
            continue
        indent = len(line) - len(line.lstrip())
        body = line.strip()
        if indent == 0:
            key, sep, value = body.partition(":")
            if not sep:
                raise ValueError(f"line {number}: expected `key: value`")
            in_checks, current, open_list = key == "checks", None, None
            if not in_checks:
                top[key.strip()] = _scalar(value)
            continue
        if not in_checks:
            raise ValueError(f"line {number}: unexpected indentation")
        if body.startswith("- ") and open_list is not None and ":" not in body:
            open_list.append(_scalar(body[2:]))
            continue
        if body.startswith("- "):
            current, open_list = {}, None
            checks.append((number, current))
            body = body[2:]
        if current is None:
            raise ValueError(f"line {number}: a check must start with `- `")
        key, sep, value = body.partition(":")
        if not sep:
            raise ValueError(f"line {number}: expected `key: value`")
        if value.strip():
            current[key.strip()] = _scalar(value)
            open_list = None
        else:
            open_list = []
            current[key.strip()] = open_list
    return top, checks


def load_evidence(config: Config, report: Report) -> None:
    path = config.root / config.evidence
    if not path.is_file():
        return
    try:
        top, entries = parse_manifest(path.read_text(encoding="utf-8"))
    except (ValueError, json.JSONDecodeError) as error:
        raise ConfigurationError(f"{config.evidence}: {error}") from error
    if top.get("version", 1) != 1:
        raise ConfigurationError(f"{config.evidence}: version must be 1")
    if isinstance(top.get("results"), str):
        config.results = str(top["results"])
    for line, entry in entries:
        ident = str(entry.get("id") or "-")
        missing = [name for name in CHECK_FIELDS if not entry.get(name)]
        if missing:
            report.add(
                config.evidence,
                "check-incomplete",
                ident,
                f"line {line}: missing {', '.join(missing)}",
            )
            continue
        if entry["kind"] not in CHECK_KINDS:
            report.add(
                config.evidence,
                "check-kind",
                ident,
                f"line {line}: kind must be one of {', '.join(CHECK_KINDS)}",
            )
        proves = entry["proves"] if isinstance(entry["proves"], list) else [entry["proves"]]
        if ident in report.checks:
            report.add(
                config.evidence, "duplicate-check", ident, f"line {line}: check id declared twice"
            )
            continue
        report.checks[ident] = Check(
            ident,
            str(entry["kind"]),
            str(entry["command"]),
            str(entry["lane"]),
            tuple(str(item) for item in proves),
            line,
        )


def load_lock(config: Config) -> dict[str, str] | None:
    if not config.lock:
        return None
    path = config.root / config.lock
    if not path.is_file():
        return {}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except json.JSONDecodeError as error:
        raise ConfigurationError(f"{config.lock} is not valid JSON: {error}") from error
    if (
        not isinstance(data, dict)
        or data.get("version") != 1
        or not isinstance(data.get("criteria"), dict)
    ):
        raise ConfigurationError(f'{config.lock} must be {{"version": 1, "criteria": {{...}}}}')
    return {str(key): str(value) for key, value in data["criteria"].items()}


def write_lock(config: Config, report: Report) -> None:
    assert config.lock  # noqa: S101
    body = {
        "version": 1,
        "criteria": {k: report.criteria[k].digest for k in sorted(report.criteria)},
    }
    (config.root / config.lock).write_text(json.dumps(body, indent=2) + "\n", encoding="utf-8")


def scan(config: Config) -> Report:
    report = Report()
    docs, tests = walk(config)
    for relative in docs:
        parse_doc(config, relative, report)
    for relative in tests:
        parse_test(config, relative, report)
    load_evidence(config, report)
    return report


def evaluate(config: Config, report: Report, lock: dict[str, str] | None) -> None:  # noqa: C901
    linked = {link.id for link in report.links}
    for link in report.links:
        if link.id not in report.criteria:
            report.add(
                link.path, "unknown-id", link.id, f"line {link.line}: no criterion has this id"
            )
    for check in report.checks.values():
        for ident in check.proves:
            linked.add(ident)
            if ident not in report.criteria:
                report.add(
                    config.evidence,
                    "unknown-id",
                    ident,
                    f"line {check.line}: check `{check.id}` proves an unknown criterion",
                )
    for ident, criterion in report.criteria.items():
        if criterion.pending is None and criterion.decision is None and ident not in linked:
            report.add(
                criterion.doc,
                "unlinked",
                ident,
                f"line {criterion.line}: no test or declared check proves this criterion",
            )
    if lock is None:
        return
    assert config.lock  # noqa: S101
    for ident, criterion in report.criteria.items():
        recorded = lock.get(ident)
        if recorded is None:
            report.add(
                config.lock,
                "unrecorded",
                ident,
                "new criterion; check its tests, then run with --write-lock",
            )
        elif recorded != criterion.digest:
            report.add(
                criterion.doc,
                "changed",
                ident,
                f"line {criterion.line}: text under this id changed (renumbered or reworded); "
                "make its tests follow, then run with --write-lock",
            )
    for ident in sorted(set(lock) - set(report.criteria)):
        report.add(
            config.lock,
            "retired",
            ident,
            "criterion removed; drop its tests' links, then run with --write-lock",
        )


# --- TSF claims and leaf evaluations ------------------------------------------------------------


def item_name(prefix: str, ident: str) -> str:
    return f"{prefix}-" + re.sub(r"[^A-Z0-9]+", "_", ident.upper())


def test_file_digest(path: Path) -> str:
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def criterion_fingerprint(
    root: Path, criterion: Criterion, tests: list[Link], checks: list[Check] | None = None
) -> str:
    """Digest of the criterion text and the bytes of every linked test file.

    A trusted validator recomputes this from the observed inputs, so editing a criterion or its
    tests makes previously recorded evidence stale for the gate.
    """
    files = sorted({link.path for link in tests})
    inputs: dict[str, object] = {
        "criterion": criterion.digest,
        "tests": sorted(link.test for link in tests),
        "files": {name: test_file_digest(root / name) for name in files},
    }
    if checks:
        inputs["checks"] = sorted((c.declaration() for c in checks), key=lambda d: str(d["id"]))
    encoded = json.dumps(inputs, sort_keys=True, separators=(",", ":")).encode()
    return "sha256:" + hashlib.sha256(encoded).hexdigest()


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


@dataclass(frozen=True)
class TestSelection:
    criterion: str
    test: str


def select_test(report: Report, selection: TestSelection) -> Report:
    criterion = report.criteria.get(selection.criterion)
    if criterion is None or criterion.pending is not None or criterion.decision is not None:
        raise ConfigurationError(f"expected an active criterion, got {selection.criterion!r}")
    path, separator, name = selection.test.partition("::")
    declared = f"{path}{separator}{name.partition('[')[0]}"
    matches = [
        link for link in report.tests_for(criterion.id) if link.test == declared and separator
    ]
    if len(matches) != 1:
        raise ConfigurationError(f"expected one linked test {selection.test!r} for {criterion.id}")
    (link,) = matches
    selected = Link(link.id, link.path, link.line, selection.test)
    return Report(criteria={criterion.id: criterion}, links=[selected])


@dataclass(frozen=True)
class TruDagGraph:
    executable: str
    workspace: Path

    def manage(self, *args: str, missing: str | None = None) -> str | None:
        """Return command output, or None for a specifically recognized missing item."""
        try:
            # The executable is selected by the operator and args are passed without a shell.
            result = subprocess.run(  # noqa: S603
                [self.executable, "manage", *args],
                cwd=self.workspace,
                stdin=subprocess.DEVNULL,
                capture_output=True,
                text=True,
                timeout=30,
                check=False,
            )
        except (OSError, subprocess.SubprocessError) as error:
            raise ConfigurationError(f"could not run trudag manage {args[0]}: {error}") from error
        if result.returncode == 0:
            return result.stdout.strip()
        if missing is not None and missing in result.stderr.splitlines():
            return None
        raise ConfigurationError(f"trudag manage {args[0]} failed: {result.stderr.strip()}")

    def item_exists(self, ident: str) -> bool:
        if self.manage("show-item", ident, missing=f"Cannot get non-existent item {ident}") is None:
            return False
        if self.manage("show-item", "--path", ident) != str(
            (self.workspace / f"{ident}.md").resolve()
        ):
            raise ConfigurationError(f"graph item {ident} already refers to another file")
        return True

    def ensure_item(self, ident: str) -> None:
        if not self.item_exists(ident):
            self.manage("add-item", f"{ident}.md")

    def ensure_link(self, claim: str, leaf: str) -> None:
        status = self.manage("show-link", claim, leaf)
        if status == f"{claim} -> {leaf} => UNLINKED":
            self.manage("create-link", claim, leaf)
        elif status != f"{claim} -> {leaf} => LINKED":
            raise ConfigurationError(f"review existing link {claim} -> {leaf}: {status}")


def generate_test_eval(
    config: Config, report: Report, selection: TestSelection, graph: TruDagGraph, decision: str
) -> dict[str, object]:
    selected = select_test(report, selection)
    criterion = selected.criteria[selection.criterion]
    if not (graph.workspace / ".dotstop.dot").is_file():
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


def record_check(  # noqa: PLR0913, PLR0917
    config: Config, report: Report, ident: str, candidate: str, exit_code: int, log: Path
) -> Path:
    """Record one run of a declared check for a candidate: its exit code and log fingerprint."""
    check = report.checks.get(ident)
    if check is None:
        raise ConfigurationError(f"no declared check `{ident}` in {config.evidence}")
    try:
        digest = "sha256:" + hashlib.sha256(log.read_bytes()).hexdigest()
    except OSError as error:
        raise ConfigurationError(f"cannot read log {log}: {error}") from error
    target = config.root / config.results / f"{ident}.json"
    target.parent.mkdir(parents=True, exist_ok=True)
    body = {
        **check.declaration(),
        "candidate": candidate,
        "exit_code": exit_code,
        "log": str(log),
        "log_fingerprint": digest,
    }
    publish_text(target, json.dumps(body, indent=2) + "\n")
    return target


def check_result(root: Path, results: str, check: Check, candidate: str) -> str:
    """`pass`, `fail` or `incomplete` for a declared check on `candidate`, for a trusted validator.

    Absent, unreadable, other-candidate or other-declaration results, and logs whose fingerprint
    no longer matches, are incomplete: only a fresh, scoped record counts as evidence.
    """
    try:
        record = json.loads((root / results / f"{check.id}.json").read_text(encoding="utf-8"))
        log = Path(record["log"])
        log = log if log.is_absolute() else root / log
        digest = "sha256:" + hashlib.sha256(log.read_bytes()).hexdigest()
    except (OSError, ValueError, KeyError, TypeError):
        return "incomplete"
    if record.get("candidate") != candidate or digest != record.get("log_fingerprint"):
        return "incomplete"
    if any(record.get(key) != value for key, value in check.declaration().items()):
        return "incomplete"
    if not isinstance(record.get("exit_code"), int):
        return "incomplete"
    return "pass" if record["exit_code"] == 0 else "fail"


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


# --- command line -------------------------------------------------------------------------------


def read_config_values(root: Path, config_path: Path | None) -> dict[str, object]:
    values: dict[str, object] = {}
    if config_path:
        path = config_path if config_path.is_absolute() else root / config_path
        try:
            loaded = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as error:
            raise ConfigurationError(f"cannot read {path}: {error}") from error
        if not isinstance(loaded, dict):
            raise ConfigurationError(f"{path} must hold a JSON object")
        unknown = set(loaded) - {
            "docs",
            "exclude",
            "tests",
            "section",
            "id_pattern",
            "lock",
            "evidence",
        }
        if unknown:
            raise ConfigurationError(f"unknown criteria settings: {', '.join(sorted(unknown))}")
        values.update(loaded)
    return values


def criteria_config(root: Path, config_path: Path | None) -> Config:
    root = root.resolve()
    return build_config(root, read_config_values(root, config_path))


def build_config(root: Path, values: dict[str, object]) -> Config:
    for key in ("docs", "exclude", "tests"):
        if key in values:
            items = values[key]
            if not isinstance(items, (list, tuple)) or not all(
                isinstance(item, str) for item in items
            ):
                raise ConfigurationError(f"criteria setting {key} must be a list")
            values[key] = tuple(items)
    for key in ("section", "id_pattern", "lock", "evidence"):
        if (
            key in values
            and not (key == "lock" and values[key] is None)
            and not isinstance(values[key], str)
        ):
            raise ConfigurationError(f"criteria setting {key} must be a string")
    return Config(root=root, **values)  # type: ignore[arg-type]


def load_config(args: argparse.Namespace) -> Config:
    root = args.root.resolve()
    values = read_config_values(root, args.config)
    for key in ("docs", "exclude", "tests"):
        given = getattr(args, key)
        if given:
            values[key] = given
    for key in ("section", "id_pattern", "lock", "evidence"):
        if getattr(args, key) is not None:
            values[key] = getattr(args, key)
    if args.no_lock:
        values["lock"] = None
    return build_config(root, values)


def relevant(config: Config, changed: list[str]) -> bool:
    return any(
        matches(path, config.docs)
        or matches(path, config.tests)
        or path in (config.lock, config.evidence)
        for path in changed
        if not matches(path, config.exclude)
    )


def criteria_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="delivery-assurance criteria",
        description="Check that every requirement criterion has a stable id and linked tests.",
    )
    parser.add_argument("--root", type=Path, default=Path(), help="repository root (default .)")
    parser.add_argument(
        "--config", type=Path, help="JSON settings: docs, exclude, tests, section, id_pattern, lock"
    )
    parser.add_argument(
        "--docs", action="append", help="glob of requirement documents (repeatable)"
    )
    parser.add_argument(
        "--exclude", action="append", help="glob excluded from the scan (repeatable)"
    )
    parser.add_argument("--tests", action="append", help="glob of test files (repeatable)")
    parser.add_argument("--section", help=f"criteria heading (default {DEFAULT_SECTION!r})")
    parser.add_argument(
        "--id-pattern", dest="id_pattern", help="regex with named groups id and optional slug"
    )
    parser.add_argument("--lock", help=f"criteria lock file (default {DEFAULT_LOCK})")
    parser.add_argument(
        "--evidence", help=f"evidence manifest of named checks (default {DEFAULT_EVIDENCE})"
    )
    parser.add_argument(
        "--record-check", metavar="ID", help="record a run of a declared check, then exit"
    )
    parser.add_argument(
        "--candidate", help="with --record-check: the candidate commit the run checked"
    )
    parser.add_argument("--exit-code", type=int, help="with --record-check: the check's exit code")
    parser.add_argument("--log", type=Path, help="with --record-check: the check's full log")
    parser.add_argument("--no-lock", action="store_true", help="skip renumbering detection")
    parser.add_argument(
        "--write-lock", action="store_true", help="record current criterion texts in the lock"
    )
    parser.add_argument(
        "--changed", nargs="*", help="changed paths; exit 0 at once if none is a doc, test or lock"
    )
    parser.add_argument(
        "--emit-tsf", type=Path, metavar="DIR", help="write claims and leaf evaluations into DIR"
    )
    parser.add_argument(
        "--from-test",
        nargs=2,
        metavar=("CRITERION", "TEST"),
        help="register one linked test in the --emit-tsf graph and print a policy preview",
    )
    parser.add_argument(
        "--trudag", default="trudag", help="trusted TruDAG executable for --from-test"
    )
    parser.add_argument(
        "--policy", type=Path, help="with --emit-tsf: refresh generated evaluations in this policy"
    )
    parser.add_argument(
        "--decision", default="merge", help="policy decision to refresh (default merge)"
    )
    parser.add_argument(
        "--json", action="store_true", help="print the criteria, links and findings as JSON"
    )
    return parser


def main(argv: list[str] | None = None) -> int:  # noqa: C901, PLR0912
    args = criteria_parser().parse_args(argv)
    try:
        config = load_config(args)
        if args.changed is not None and not relevant(config, args.changed):
            return 0
        report = scan(config)
        if args.from_test:
            if not args.emit_tsf or args.policy:
                raise ConfigurationError(
                    "--from-test requires --emit-tsf and previews policy on stdout"
                )
            selection = TestSelection(*args.from_test)
            graph = TruDagGraph(args.trudag, args.emit_tsf.resolve())
            preview = generate_test_eval(config, report, selection, graph, args.decision)
            print(json.dumps(preview, indent=2))
            return 0
        if args.record_check:
            if not args.candidate or args.exit_code is None or args.log is None:
                raise ConfigurationError("--record-check needs --candidate, --exit-code and --log")
            print(
                record_check(
                    config, report, args.record_check, args.candidate, args.exit_code, args.log
                )
            )
            return 0
        if args.write_lock:
            if not config.lock:
                raise ConfigurationError("--write-lock needs a lock path")
            write_lock(config, report)
        lock = load_lock(config)
        evaluate(config, report, lock)
        commands = (
            emit_tsf(config, report, args.emit_tsf, args.policy, args.decision)[0]
            if args.emit_tsf
            else []
        )
    except ConfigurationError as error:
        print(f"delivery-assurance criteria: {error}", file=sys.stderr)
        return 2
    if args.json:
        print(
            json.dumps(
                {
                    "criteria": [
                        {
                            "id": c.id,
                            "doc": c.doc,
                            "line": c.line,
                            "pending": c.pending,
                            "decision": c.decision,
                            "tests": sorted({link.test for link in report.tests_for(c.id)}),
                            "checks": sorted(k.id for k in report.checks_for(c.id)),
                        }
                        for c in report.criteria.values()
                    ],
                    "findings": [
                        dict(zip(("path", "code", "id", "detail"), f, strict=True))
                        for f in sorted(report.findings)
                    ],
                },
                indent=2,
            )
        )
    for path, code, ident, detail in sorted(report.findings):
        print(f"{path}: {code}: {ident}: {detail}", file=sys.stderr)
    for command in commands:
        print(command)
    pending = [c for c in report.criteria.values() if c.pending is not None]
    decided = sum(1 for c in report.criteria.values() if c.decision is not None)
    if (pending or decided) and not args.json:
        print(
            f"criteria: {len(report.criteria)}, pending: {len(pending)}, decision: {decided}",
            file=sys.stderr,
        )
        for criterion in pending:
            print(f"  pending {criterion.id}: {criterion.pending}", file=sys.stderr)
    return 1 if report.findings else 0


if __name__ == "__main__":
    raise SystemExit(main())
