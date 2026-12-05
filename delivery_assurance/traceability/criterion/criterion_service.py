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
TSF emission lives in `criteria_tsf`; terminal output and exit codes live in `cli`.
"""

from __future__ import annotations

import ast
import datetime as dt
import fnmatch
import hashlib
import json
import os
import re
from dataclasses import dataclass, field
from enum import Enum
from pathlib import Path

from delivery_assurance.platform.documents import URL, publish_text, valid_date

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
DEFAULT_PENDING_MAX_DAYS = 90
EXPIRY_WARNING_DAYS = 14
CHECK_KINDS = ("gate", "smoke", "ci-check")
CHECK_FIELDS = ("id", "kind", "command", "lane", "proves")
GENERATED_BY = "delivery-assurance criteria"
CLAIM_PREFIX = "CRIT"
EVAL_PREFIX = "CRITEVAL"

_HEADING = re.compile(r"^(?P<level>#{1,6})\s+(?P<title>.+?)\s*#*\s*$")
_ITEM = re.compile(r"^(?:[-*+]|\d+[.)])\s+(?P<body>.*)$")
_PENDING = re.compile(r"^\s*\(pending(?::\s*(?P<reason>[^)]*))?\)")
_DECISION = re.compile(r"^\s*\(decision(?::\s*(?P<body>[^)]*))?\)")
_EXPIRY = re.compile(r";\s*(?P<key>until|review):\s*(?P<date>[^;]*?)\s*$")
_ANY_ID = r"[A-Za-z0-9][A-Za-z0-9_.-]*[0-9]"
_MARKER = re.compile(r"\bmark\.criterion\(\s*(?P<args>[^)]*)\)")
_DOCSTRING = re.compile(
    r"^\s*(?:#\s*|[rRuU]?(?:\"\"\"|\'\'\'|\"|\'))?Criterion:\s*(?P<ids>.+?)\s*(?:\"\"\"|\'\'\'|\"|\')?\s*$"
)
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
    decision: dict[str, str] | None = None  # approver, date, record and optional review date
    until: str | None = None  # explicit expiry of a pending criterion, YYYY-MM-DD

    @property
    def digest(self) -> str:
        normal = " ".join(self.text.split())
        return "sha256:" + hashlib.sha256(normal.encode()).hexdigest()


class TestOutcome(Enum):
    """The combined outcome of one test node in a run's results."""

    __test__ = False  # Not a pytest test class.

    PASSED = "passed"
    FAILED = "failed"
    SKIPPED = "skipped"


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
    pending_max_days: int = DEFAULT_PENDING_MAX_DAYS

    def __post_init__(self) -> None:
        try:
            self.compiled = re.compile(self.id_pattern)
        except re.error as error:
            raise ConfigurationError(f"invalid id_pattern: {error}") from error
        if "id" not in self.compiled.groupindex:
            raise ConfigurationError("id_pattern needs a named group `id`")


def path_matches(path: str, patterns: tuple[str, ...]) -> bool:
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
            if path_matches(relative, config.exclude):
                continue
            if path_matches(relative, config.docs):
                docs.append(relative)
            elif path_matches(relative, config.tests):
                tests.append(relative)
    return sorted(docs), sorted(tests)


def slug(path: str) -> str:
    return Path(path).stem.lower()


def read(config: Config, relative: str) -> str:
    try:
        return (config.root / relative).read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError) as error:
        raise ConfigurationError(f"cannot read {relative}: {error}") from error


def parse_doc(config: Config, relative: str, report: Report) -> None:
    lines = read(config, relative).splitlines()
    for number, body in _criterion_entries(config, lines):
        _parse_criterion(config, relative, number, " ".join(body), report)


def _criterion_entries(config: Config, lines: list[str]) -> list[tuple[int, list[str]]]:
    """Return (line, body lines) of each top-level list item in the criteria section."""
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
    return entries


def _parse_criterion(config: Config, relative: str, number: int, text: str, report: Report) -> None:
    found = config.compiled.match(text)
    if not found:
        report.add(relative, "missing-id", "-", f"line {number}: criterion has no id: {text[:70]}")
        return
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
    pending, until, rest = _parse_pending(relative, number, ident, rest, report)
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
        return
    report.criteria[ident] = Criterion(
        ident, relative, number, rest.strip(), pending, decision, until
    )


def _parse_pending(
    relative: str, number: int, ident: str, rest: str, report: Report
) -> tuple[str | None, str | None, str]:
    """Return the pending reason, its expiry date and the text after the marker."""
    status = _PENDING.match(rest)
    if not status:
        return None, None, rest
    pending, until = _split_expiry(
        (status.group("reason") or "").strip(), "until", relative, number, ident, report
    )
    if not pending:
        report.add(
            relative,
            "pending-without-reason",
            ident,
            f"line {number}: write (pending: <reason>)",
        )
        pending = "(no reason)"
    return pending, until, rest[status.end() :]


def _split_expiry(  # noqa: PLR0913, PLR0917
    body: str, key: str, relative: str, number: int, ident: str, report: Report
) -> tuple[str, str | None]:
    """Separate a trailing `; until: YYYY-MM-DD` or `; review: YYYY-MM-DD` from a marker body."""
    found = _EXPIRY.search(body)
    if found is None:
        return body, None
    if found.group("key") != key or not valid_date(found.group("date")):
        report.add(
            relative, "expiry-invalid", ident, f"line {number}: write `; {key}: <YYYY-MM-DD>`"
        )
        return body[: found.start()].strip(), None
    return body[: found.start()].strip(), found.group("date")


def parse_decision(  # noqa: PLR0913, PLR0917
    config: Config, relative: str, number: int, ident: str, body: str, report: Report
) -> dict[str, str]:
    """`approver, YYYY-MM-DD, record[; review: YYYY-MM-DD]`: the record is a URL or a file."""
    body, review = _split_expiry(body, "review", relative, number, ident, report)
    parts = [part.strip() for part in body.split(",")]
    decision_fields = 3
    if len(parts) != decision_fields or not all(parts) or not valid_date(parts[1]):
        report.add(
            relative,
            "decision-incomplete",
            ident,
            f"line {number}: write (decision: <approver>, <YYYY-MM-DD>, <PR URL or decision doc>)",
        )
        return {"approver": body, "date": "", "record": ""}
    approver, date, record = parts
    if not URL.match(record) and not (config.root / record).is_file():
        report.add(
            relative, "decision-record-missing", ident, f"line {number}: no record at {record}"
        )
    decided = {"approver": approver, "date": date, "record": record}
    if review is not None:
        decided["review"] = review
    return decided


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


def parse_manifest(text: str) -> tuple[dict[str, object], list[tuple[int, dict[str, object]]]]:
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
    manifest = _YamlManifest()
    for number, raw in enumerate(text.splitlines(), start=1):
        manifest.feed(number, raw)
    return manifest.top, manifest.checks


def _manifest_pair(number: int, body: str) -> tuple[str, str]:
    key, sep, value = body.partition(":")
    if not sep:
        raise ValueError(f"line {number}: expected `key: value`")
    return key, value


@dataclass
class _YamlManifest:
    """Line-by-line state of the YAML-subset evidence manifest parser."""

    top: dict[str, object] = field(default_factory=dict)
    checks: list[tuple[int, dict[str, object]]] = field(default_factory=list)
    current: dict[str, object] | None = None
    open_list: list[object] | None = None
    in_checks: bool = False

    def feed(self, number: int, raw: str) -> None:
        line = raw.split(" #", 1)[0].rstrip() if not raw.lstrip().startswith("#") else ""
        if not line.strip():
            return
        indent = len(line) - len(line.lstrip())
        if indent == 0:
            self._top_level(number, line.strip())
        else:
            self._check_line(number, line.strip())

    def _top_level(self, number: int, body: str) -> None:
        key, value = _manifest_pair(number, body)
        self.in_checks, self.current, self.open_list = key == "checks", None, None
        if not self.in_checks:
            self.top[key.strip()] = _scalar(value)

    def _check_line(self, number: int, body: str) -> None:
        if not self.in_checks:
            raise ValueError(f"line {number}: unexpected indentation")
        if body.startswith("- ") and self.open_list is not None and ":" not in body:
            self.open_list.append(_scalar(body[2:]))
            return
        if body.startswith("- "):
            self.current, self.open_list = {}, None
            self.checks.append((number, self.current))
            body = body[2:]
        if self.current is None:
            raise ValueError(f"line {number}: a check must start with `- `")
        key, value = _manifest_pair(number, body)
        if value.strip():
            self.current[key.strip()] = _scalar(value)
            self.open_list = None
        else:
            self.open_list = []
            self.current[key.strip()] = self.open_list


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


@dataclass(frozen=True)
class Lock:
    """Committed digests of criterion texts and the day each pending criterion was first locked."""

    criteria: dict[str, str] = field(default_factory=dict)
    pending_since: dict[str, str] = field(default_factory=dict)


def load_lock(config: Config) -> Lock | None:
    if not config.lock:
        return None
    path = config.root / config.lock
    if not path.is_file():
        return Lock()
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except json.JSONDecodeError as error:
        raise ConfigurationError(f"{config.lock} is not valid JSON: {error}") from error
    if (
        not isinstance(data, dict)
        or data.get("version") != 1
        or not isinstance(data.get("criteria"), dict)
        or not isinstance(data.get("pending_since", {}), dict)
    ):
        raise ConfigurationError(f'{config.lock} must be {{"version": 1, "criteria": {{...}}}}')
    since = {str(key): str(value) for key, value in data.get("pending_since", {}).items()}
    if not all(valid_date(value) for value in since.values()):
        raise ConfigurationError(f"{config.lock} pending_since values must be YYYY-MM-DD dates")
    return Lock({str(key): str(value) for key, value in data["criteria"].items()}, since)


def write_lock(config: Config, report: Report, previous: Lock | None, today: dt.date) -> None:
    """Record criterion digests; keep each pending criterion's first-locked day, else today."""
    assert config.lock  # noqa: S101
    earlier = previous.pending_since if previous is not None else {}
    body: dict[str, object] = {
        "version": 1,
        "criteria": {k: report.criteria[k].digest for k in sorted(report.criteria)},
    }
    since = {
        ident: earlier.get(ident, today.isoformat())
        for ident in sorted(report.criteria)
        if report.criteria[ident].pending is not None
    }
    if since:
        body["pending_since"] = since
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


def _check_links(report: Report) -> None:
    for link in report.links:
        if link.id not in report.criteria:
            report.add(
                link.path, "unknown-id", link.id, f"line {link.line}: no criterion has this id"
            )
        if "::" not in link.test:
            report.add(
                link.path,
                "link-without-test",
                link.id,
                f"line {link.line}: no test definition follows this link",
            )


def evaluate(config: Config, report: Report, lock: Lock | None) -> None:  # noqa: C901
    linked = {link.id for link in report.links}
    _check_links(report)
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
        recorded = lock.criteria.get(ident)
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
    for ident in sorted(set(lock.criteria) - set(report.criteria)):
        report.add(
            config.lock,
            "retired",
            ident,
            "criterion removed; drop its tests' links, then run with --write-lock",
        )


def evaluate_expiry(config: Config, report: Report, lock: Lock | None, today: dt.date) -> list[str]:
    """Report expired pending criteria and decisions due for review; return early warnings.

    A pending criterion expires on its `until` date or `pending_max_days` after the lock first
    recorded it. A decision expires only when it names a `review` date.
    """
    warnings = []
    horizon = today + dt.timedelta(days=EXPIRY_WARNING_DAYS)
    for ident, criterion in sorted(report.criteria.items()):
        where = f"line {criterion.line}: "
        expiry: dt.date | None = None
        code, action = "", ""
        if criterion.pending is not None:
            if criterion.until is not None:
                expiry = dt.date.fromisoformat(criterion.until)
            elif lock is not None and ident in lock.pending_since:
                since = dt.date.fromisoformat(lock.pending_since[ident])
                expiry = since + dt.timedelta(days=config.pending_max_days)
            elif lock is not None:
                report.add(
                    criterion.doc,
                    "pending-unrecorded",
                    ident,
                    where + "pending criterion has no recorded start; run with --write-lock",
                )
            code, action = "pending-expired", "prove it, decide it, or set a new `until`"
        elif criterion.decision is not None and "review" in criterion.decision:
            expiry = dt.date.fromisoformat(criterion.decision["review"])
            code, action = "decision-review-due", "review the decision and set a new `review`"
        if expiry is None:
            continue
        if today > expiry:
            report.add(criterion.doc, code, ident, where + f"expired {expiry}; {action}")
        elif expiry <= horizon:
            warnings.append(f"{ident} expires {expiry}: {action}")
    return warnings


def outcome_for(test: str, outcomes: dict[str, TestOutcome]) -> TestOutcome | None:
    """Find a linked test's outcome, allowing runners that prefix a JS test title with suites."""
    if test in outcomes:
        return outcomes[test]
    path, _, title = test.partition("::")
    found = [
        outcome
        for node, outcome in outcomes.items()
        if node.startswith(f"{path}::") and node.endswith(f" {title}")
    ]
    if not found:
        return None
    if TestOutcome.FAILED in found:
        return TestOutcome.FAILED
    return TestOutcome.PASSED if TestOutcome.PASSED in found else TestOutcome.SKIPPED


def evaluate_results(report: Report, outcomes: dict[str, TestOutcome]) -> dict[str, str]:
    """Report active criteria whose linked tests failed, were skipped, or did not run.

    A linked failure is a finding even when another linked test passed. Returns the outcome of
    every resolved linked test, with `not-run` for tests absent from the results.
    """
    observed: dict[str, str] = {}
    for ident, criterion in sorted(report.criteria.items()):
        if criterion.pending is not None or criterion.decision is not None:
            continue
        tests = sorted({link.test for link in report.tests_for(ident) if "::" in link.test})
        if not tests:
            continue
        states = {}
        for test in tests:
            outcome = outcome_for(test, outcomes)
            states[test] = outcome.value if outcome is not None else "not-run"
        observed.update(states)
        failing = [test for test, state in states.items() if state == "failed"]
        where = f"line {criterion.line}: "
        if failing:
            report.add(
                criterion.doc, "linked-failing", ident, where + "failed " + ", ".join(failing)
            )
        elif "passed" not in states.values():
            skipped = "skipped" in states.values()
            code = "linked-skipped" if skipped else "linked-not-run"
            detail = "every linked test was skipped" if skipped else "no linked test ran"
            report.add(criterion.doc, code, ident, where + detail)
    return observed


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
            "pending_max_days",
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
    days = values.get("pending_max_days", DEFAULT_PENDING_MAX_DAYS)
    if type(days) is not int or days < 1:
        raise ConfigurationError("criteria setting pending_max_days must be a positive integer")
    return Config(root=root, **values)  # type: ignore[arg-type]


def relevant(config: Config, changed: list[str]) -> bool:
    return any(
        path_matches(path, config.docs)
        or path_matches(path, config.tests)
        or path in (config.lock, config.evidence)
        for path in changed
        if not path_matches(path, config.exclude)
    )
