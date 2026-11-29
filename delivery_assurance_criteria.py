"""Link requirement criteria to the tests that prove them, and emit them as TSF claims.

A requirement document (for example `docs/goals/notifications.md`) lists its success criteria
under one heading. Each top-level list item there starts with a stable ID, by default
`**[notifications.SC3]**`, whose prefix is the document's slug. Tests link to criteria with a
pytest marker `@pytest.mark.criterion("notifications.SC3")`, a docstring line
`Criterion: notifications.SC3`, or a JS/TS comment `// criterion: notifications.SC3`.

The scan is static: no subprocesses, no imports of the scanned code and no dependencies.
"""

from __future__ import annotations

import argparse
import fnmatch
import hashlib
import json
import os
import re
import sys
from dataclasses import dataclass, field
from pathlib import Path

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
GENERATED_BY = "delivery-assurance criteria"
CLAIM_PREFIX = "CRIT"
EVAL_PREFIX = "CRITEVAL"

_HEADING = re.compile(r"^(?P<level>#{1,6})\s+(?P<title>.+?)\s*#*\s*$")
_ITEM = re.compile(r"^(?:[-*+]|\d+[.)])\s+(?P<body>.*)$")
_PENDING = re.compile(r"^\s*\(pending(?::\s*(?P<reason>[^)]*))?\)")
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


@dataclass
class Report:
    criteria: dict[str, Criterion] = field(default_factory=dict)
    links: list[Link] = field(default_factory=list)
    findings: list[tuple[str, str, str, str]] = field(default_factory=list)  # path, code, id, text

    def add(self, path: str, code: str, ident: str, text: str) -> None:
        self.findings.append((path, code, ident, text))

    def tests_for(self, ident: str) -> list[Link]:
        return [link for link in self.links if link.id == ident]


@dataclass
class Config:
    root: Path
    docs: tuple[str, ...] = DEFAULT_DOCS
    exclude: tuple[str, ...] = DEFAULT_EXCLUDE
    tests: tuple[str, ...] = DEFAULT_TESTS
    section: str = DEFAULT_SECTION
    id_pattern: str = DEFAULT_ID_PATTERN
    lock: str | None = DEFAULT_LOCK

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


def parse_doc(config: Config, relative: str, report: Report) -> None:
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
            report.add(relative, "missing-id", "-", f"line {number}: criterion has no id: {text[:70]}")
            continue
        ident = found.group("id")
        prefix = found.groupdict().get("slug")
        if prefix is not None and prefix != slug(relative):
            report.add(relative, "wrong-prefix", ident, f"line {number}: id prefix must be `{slug(relative)}`")
        rest = text[found.end():]
        pending = None
        status = _PENDING.match(rest)
        if status:
            pending = (status.group("reason") or "").strip()
            if not pending:
                report.add(relative, "pending-without-reason", ident, f"line {number}: write (pending: <reason>)")
                pending = "(no reason)"
            rest = rest[status.end():]
        if ident in report.criteria:
            other = report.criteria[ident]
            report.add(relative, "duplicate-id", ident, f"line {number}: also {other.doc} line {other.line}")
            continue
        report.criteria[ident] = Criterion(ident, relative, number, rest.strip(), pending)


def _ids(text: str) -> list[str]:
    return [part for part in re.split(r"[\s,]+", text.strip().strip("\"'")) if re.fullmatch(_ANY_ID, part)]


def parse_test(config: Config, relative: str, report: Report) -> None:
    lines = read(config, relative).splitlines()
    python = relative.endswith(".py")
    last_def: str | None = None
    for index, line in enumerate(lines):
        found: list[str] = []
        name: str | None = None
        if python:
            definition = _PY_DEF.match(line)
            if definition:
                last_def = definition.group("name")
            marker = _MARKER.search(line)
            if marker:
                found = _QUOTED.findall(marker.group("args"))
                name = next(
                    (m.group("name") for m in map(_PY_DEF.match, lines[index + 1 : index + 12]) if m), None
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
                    (m.group("name") for m in map(_JS_TEST.search, lines[index : index + 6]) if m), None
                )
        for ident in found:
            test = f"{relative}::{name}" if name else relative
            report.links.append(Link(ident, relative, index + 1, test))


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
    if not isinstance(data, dict) or data.get("version") != 1 or not isinstance(data.get("criteria"), dict):
        raise ConfigurationError(f"{config.lock} must be {{\"version\": 1, \"criteria\": {{...}}}}")
    return {str(key): str(value) for key, value in data["criteria"].items()}


def write_lock(config: Config, report: Report) -> None:
    assert config.lock
    body = {"version": 1, "criteria": {k: report.criteria[k].digest for k in sorted(report.criteria)}}
    (config.root / config.lock).write_text(json.dumps(body, indent=2) + "\n", encoding="utf-8")


def scan(config: Config) -> Report:
    report = Report()
    docs, tests = walk(config)
    for relative in docs:
        parse_doc(config, relative, report)
    for relative in tests:
        parse_test(config, relative, report)
    return report


def evaluate(config: Config, report: Report, lock: dict[str, str] | None) -> None:
    linked = {link.id for link in report.links}
    for link in report.links:
        if link.id not in report.criteria:
            report.add(link.path, "unknown-id", link.id, f"line {link.line}: no criterion has this id")
    for ident, criterion in report.criteria.items():
        if criterion.pending is None and ident not in linked:
            report.add(criterion.doc, "unlinked", ident, f"line {criterion.line}: no test links this criterion")
    if lock is None:
        return
    assert config.lock
    for ident, criterion in report.criteria.items():
        recorded = lock.get(ident)
        if recorded is None:
            report.add(config.lock, "unrecorded", ident, "new criterion; check its tests, then run with --write-lock")
        elif recorded != criterion.digest:
            report.add(
                criterion.doc,
                "changed",
                ident,
                f"line {criterion.line}: text under this id changed (renumbered or reworded); "
                "make its tests follow, then run with --write-lock",
            )
    for ident in sorted(set(lock) - set(report.criteria)):
        report.add(config.lock, "retired", ident, "criterion removed; drop its tests' links, then run with --write-lock")


# --- TSF claims and leaf evaluations ------------------------------------------------------------


def item_name(prefix: str, ident: str) -> str:
    return f"{prefix}-" + re.sub(r"[^A-Z0-9]+", "_", ident.upper())


def criterion_fingerprint(root: Path, criterion: Criterion, tests: list[Link]) -> str:
    """Digest of the criterion text and the bytes of every linked test file.

    A trusted validator recomputes this from the observed inputs, so editing a criterion or its
    tests makes previously recorded evidence stale for the gate.
    """

    files = sorted({link.path for link in tests})
    inputs = {
        "criterion": criterion.digest,
        "tests": sorted(link.test for link in tests),
        "files": {name: hashlib.sha256((root / name).read_bytes()).hexdigest() for name in files},
    }
    encoded = json.dumps(inputs, sort_keys=True, separators=(",", ":")).encode()
    return "sha256:" + hashlib.sha256(encoded).hexdigest()


def _frontmatter_generated(path: Path) -> bool:
    try:
        head = path.read_text(encoding="utf-8").split("\n---", 1)[0]
    except OSError:
        return False
    return f"generated-by: {GENERATED_BY}" in head


def emit_tsf(config: Config, report: Report, workspace: Path, policy: Path | None, decision: str) -> list[str]:
    """Write one claim and one leaf evaluation per active criterion; return trudag commands to link new ones.

    Only files marked `generated-by: delivery-assurance criteria` are rewritten or removed, so
    claims written by hand (for example through onboard-subsystem-assurance) stay intact.
    """

    workspace.mkdir(parents=True, exist_ok=True)
    wanted: dict[str, str] = {}
    fingerprints: dict[str, str] = {}
    commands: list[str] = []
    for ident, criterion in sorted(report.criteria.items()):
        if criterion.pending is not None:
            continue
        tests = report.tests_for(ident)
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
        test_list = "".join(f"            - {json.dumps(link.test)}\n" for link in sorted(set(tests), key=lambda l: l.test))
        fingerprints[leaf] = criterion_fingerprint(config.root, criterion, tests)
        wanted[leaf] = (
            f"---\nnormative: true\ngenerated-by: {GENERATED_BY}\ncriterion: {ident}\n"
            f"evidence:\n    type: criterion_tests\n    configuration:\n        id: {leaf}\n"
            f"        criterion: {ident}\n        fingerprint: {fingerprints[leaf]}\n        tests:\n{test_list}"
            f"references:\n{references}---\n\n"
            f"The linked tests for {ident} pass on the candidate.\n"
        )
    for name, body in wanted.items():
        path = workspace / f"{name}.md"
        if path.exists() and not _frontmatter_generated(path):
            raise ConfigurationError(f"{path} exists and was not generated; refusing to overwrite it")
        if not path.exists():
            commands.append(f"trudag manage add-item {name}.md")
        path.write_text(body, encoding="utf-8")
    for ident in sorted(report.criteria):
        if report.criteria[ident].pending is None:
            claim, leaf = item_name(CLAIM_PREFIX, ident), item_name(EVAL_PREFIX, ident)
            if any(c.endswith(f" {leaf}.md") for c in commands):
                commands.append(f"trudag manage create-link {claim} {leaf}")
    for path in sorted(workspace.glob(f"{CLAIM_PREFIX}*.md")):
        if path.stem not in wanted and _frontmatter_generated(path):
            path.unlink()
            commands.append(f"trudag manage remove-item {path.stem}")
    if policy is not None:
        refresh_policy(policy, decision, fingerprints)
    return commands


def refresh_policy(policy: Path, decision: str, fingerprints: dict[str, str]) -> None:
    """Replace this tool's generated evaluations in one decision; keep every other entry."""

    data = json.loads(policy.read_text(encoding="utf-8")) if policy.exists() else {"version": 1, "decisions": {}}
    entries = data.setdefault("decisions", {}).setdefault(decision, {})
    for key in [key for key in entries if key.startswith(f"{EVAL_PREFIX}-")]:
        del entries[key]
    entries.update(fingerprints)
    data["decisions"][decision] = dict(sorted(entries.items()))
    policy.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")


# --- command line -------------------------------------------------------------------------------


def load_config(args: argparse.Namespace) -> Config:
    root = args.root.resolve()
    values: dict[str, object] = {}
    if args.config:
        path = args.config if args.config.is_absolute() else root / args.config
        try:
            loaded = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as error:
            raise ConfigurationError(f"cannot read {path}: {error}") from error
        if not isinstance(loaded, dict):
            raise ConfigurationError(f"{path} must hold a JSON object")
        unknown = set(loaded) - {"docs", "exclude", "tests", "section", "id_pattern", "lock"}
        if unknown:
            raise ConfigurationError(f"unknown criteria settings: {', '.join(sorted(unknown))}")
        values.update(loaded)
    for key in ("docs", "exclude", "tests"):
        given = getattr(args, key)
        if given:
            values[key] = given
        if key in values:
            values[key] = tuple(str(item) for item in values[key])  # type: ignore[union-attr]
    for key in ("section", "id_pattern", "lock"):
        if getattr(args, key) is not None:
            values[key] = getattr(args, key)
    if args.no_lock:
        values["lock"] = None
    return Config(root=root, **values)  # type: ignore[arg-type]


def relevant(config: Config, changed: list[str]) -> bool:
    return any(
        matches(path, config.docs) or matches(path, config.tests) or path == config.lock
        for path in changed
        if not matches(path, config.exclude)
    )


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="delivery-assurance criteria",
        description="Check that every requirement criterion has a stable id and linked tests.",
    )
    parser.add_argument("--root", type=Path, default=Path("."), help="repository root (default .)")
    parser.add_argument("--config", type=Path, help="JSON settings: docs, exclude, tests, section, id_pattern, lock")
    parser.add_argument("--docs", action="append", help="glob of requirement documents (repeatable)")
    parser.add_argument("--exclude", action="append", help="glob excluded from the scan (repeatable)")
    parser.add_argument("--tests", action="append", help="glob of test files (repeatable)")
    parser.add_argument("--section", help=f"criteria heading (default {DEFAULT_SECTION!r})")
    parser.add_argument("--id-pattern", dest="id_pattern", help="regex with named groups id and optional slug")
    parser.add_argument("--lock", help=f"criteria lock file (default {DEFAULT_LOCK})")
    parser.add_argument("--no-lock", action="store_true", help="skip renumbering detection")
    parser.add_argument("--write-lock", action="store_true", help="record current criterion texts in the lock")
    parser.add_argument("--changed", nargs="*", help="changed paths; exit 0 at once if none is a doc, test or lock")
    parser.add_argument("--emit-tsf", type=Path, metavar="DIR", help="write claims and leaf evaluations into DIR")
    parser.add_argument("--policy", type=Path, help="with --emit-tsf: refresh generated evaluations in this policy")
    parser.add_argument("--decision", default="merge", help="policy decision to refresh (default merge)")
    parser.add_argument("--json", action="store_true", help="print the criteria, links and findings as JSON")
    args = parser.parse_args(argv)
    try:
        config = load_config(args)
        if args.changed is not None and not relevant(config, args.changed):
            return 0
        report = scan(config)
        if args.write_lock:
            if not config.lock:
                raise ConfigurationError("--write-lock needs a lock path")
            write_lock(config, report)
        lock = load_lock(config)
        evaluate(config, report, lock)
        commands = emit_tsf(config, report, args.emit_tsf, args.policy, args.decision) if args.emit_tsf else []
    except ConfigurationError as error:
        print(f"delivery-assurance criteria: {error}", file=sys.stderr)
        return 2
    if args.json:
        print(json.dumps({
            "criteria": [
                {"id": c.id, "doc": c.doc, "line": c.line, "pending": c.pending,
                 "tests": sorted({l.test for l in report.tests_for(c.id)})}
                for c in report.criteria.values()
            ],
            "findings": [dict(zip(("path", "code", "id", "detail"), f)) for f in sorted(report.findings)],
        }, indent=2))
    for path, code, ident, detail in sorted(report.findings):
        print(f"{path}: {code}: {ident}: {detail}", file=sys.stderr)
    for command in commands:
        print(command)
    pending = [c for c in report.criteria.values() if c.pending is not None]
    if pending and not args.json:
        print(f"criteria: {len(report.criteria)}, pending: {len(pending)}", file=sys.stderr)
        for criterion in pending:
            print(f"  pending {criterion.id}: {criterion.pending}", file=sys.stderr)
    return 1 if report.findings else 0


if __name__ == "__main__":
    raise SystemExit(main())
