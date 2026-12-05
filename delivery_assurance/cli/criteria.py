"""Check that every requirement criterion has a stable ID and linked evidence."""

import argparse
import datetime as dt
import json
import sys
from pathlib import Path

from delivery_assurance.adapters.junit import read_junit
from delivery_assurance.adapters.trudag import GraphCommandError, TruDagGraph
from delivery_assurance.criteria import (
    DEFAULT_EVIDENCE,
    DEFAULT_LOCK,
    DEFAULT_SECTION,
    Config,
    ConfigurationError,
    TestSelection,
    build_config,
    evaluate,
    evaluate_expiry,
    evaluate_results,
    load_lock,
    read_config_values,
    record_check,
    relevant,
    scan,
    write_lock,
)
from delivery_assurance.criteria_tsf import emit_tsf, generate_test_eval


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
        "--today",
        type=dt.date.fromisoformat,
        metavar="YYYY-MM-DD",
        help="date used for pending and decision expiry (default: today)",
    )
    parser.add_argument(
        "--test-results",
        action="append",
        type=Path,
        metavar="JUNIT_XML",
        help="JUnit XML from the test run; report linked tests that failed, skipped or did not run",
    )
    parser.add_argument(
        "--json", action="store_true", help="print the criteria, links and findings as JSON"
    )
    return parser


def main(argv: list[str]) -> int:  # noqa: C901, PLR0912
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
        today = args.today or dt.datetime.now(dt.UTC).date()
        if args.write_lock:
            if not config.lock:
                raise ConfigurationError("--write-lock needs a lock path")
            write_lock(config, report, load_lock(config), today)
        lock = load_lock(config)
        evaluate(config, report, lock)
        expiring = evaluate_expiry(config, report, lock, today)
        observed: dict[str, str] = {}
        if args.test_results:
            reports = [
                path if path.is_absolute() else config.root / path for path in args.test_results
            ]
            outcomes = read_junit(reports, {link.path for link in report.links})
            observed = evaluate_results(report, outcomes)
        commands = (
            emit_tsf(config, report, args.emit_tsf, args.policy, args.decision)[0]
            if args.emit_tsf
            else []
        )
    except (ConfigurationError, GraphCommandError) as error:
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
                            "until": c.until,
                            "decision": c.decision,
                            "tests": sorted({link.test for link in report.tests_for(c.id)}),
                            "checks": sorted(k.id for k in report.checks_for(c.id)),
                            **(
                                {
                                    "test_outcomes": {
                                        link.test: observed[link.test]
                                        for link in report.tests_for(c.id)
                                        if link.test in observed
                                    }
                                }
                                if args.test_results
                                else {}
                            ),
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
    if not args.json:
        for warning in expiring:
            print(f"  expiring {warning}", file=sys.stderr)
    return 1 if report.findings else 0
