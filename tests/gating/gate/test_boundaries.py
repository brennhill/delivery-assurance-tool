"""Invalid inputs at each owning boundary produce explicit, incomplete outcomes."""

import argparse
import contextlib
import io
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from delivery_assurance.evidence.test_run.test_run_validator import pytest_evidence
from delivery_assurance.gating.gate.gate_service import (
    GateRequest,
    load_results,
    load_scores,
    verify_gate,
)
from delivery_assurance.gating.gate.gateways.trudag_scorer import TruDagScorer
from delivery_assurance.gating.policy.policy_domain import (
    obligation_fingerprint,
    required_evaluations,
)
from delivery_assurance.gating.system.system_service import (
    SystemsRequest,
    affected,
    load_plan,
    select_systems,
)
from delivery_assurance.main import main as delivery_assurance_main
from delivery_assurance.platform import arguments as cli
from delivery_assurance.platform.documents import GateError, read_json
from delivery_assurance.traceability.criterion.criterion_service import (
    Check,
    Config,
    ConfigurationError,
    TestSelection,
    check_result,
    load_lock,
    parse_manifest,
    read_config_values,
    record_check,
    scan,
    select_test,
)
from delivery_assurance.traceability.graph.gateways.trudag_graph import (
    GraphCommandError,
    TruDagGraph,
)

DIGEST = "sha256:" + "a" * 64
OBLIGATION = {
    "property": "p@1",
    "assumptions": [],
    "subject": "s@1",
    "verifier": "v@1",
    "configuration": DIGEST,
    "evaluation": DIGEST,
}


class Workspace(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)

    def write(self, name, content):
        path = self.root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content if isinstance(content, str) else json.dumps(content))
        return path


class PolicyBoundaryTests(Workspace):
    def test_invalid_obligations(self):
        cases = {
            "expected": "not an object",
            "versioned property": {**OBLIGATION, "property": " "},
            "SHA-256 evaluation": {**OBLIGATION, "evaluation": "md5:x"},
            "list of assumptions": {**OBLIGATION, "assumptions": "none"},
            "invalid verification scope": {**OBLIGATION, "verification": {"kind": "vibes"}},
        }
        for message, definition in cases.items():
            with self.subTest(message), self.assertRaisesRegex(GateError, message):
                obligation_fingerprint("E1", definition)

    def test_invalid_policies(self):
        cases = {
            "integer version 1 or 2": {"version": 3, "decisions": {}},
            "declare required evaluation IDs": {"version": 1, "decisions": {"merge": {}}},
            "stable evaluation ID for": {"version": 2, "decisions": {"merge": {"-x": OBLIGATION}}},
            "SHA-256 fingerprint": {"version": 1, "decisions": {"merge": {"E1": "nope"}}},
        }
        for message, policy in cases.items():
            with self.subTest(message), self.assertRaisesRegex(GateError, message):
                required_evaluations(self.write("policy.json", policy), "merge")


class CoreBoundaryTests(Workspace):
    def test_read_json_limits_and_rejects_invalid_input(self):
        with self.assertRaisesRegex(GateError, "exceeds 2 bytes"):
            read_json(self.write("big.json", "[1, 2]"), "doc", max_bytes=2)
        with self.assertRaisesRegex(GateError, "invalid JSON"):
            read_json(self.write("dup.json", '{"a": 1, "a": 2}'), "doc")
        with self.assertRaisesRegex(GateError, "invalid JSON"):
            read_json(self.write("nan.json", "[NaN]"), "doc")
        with self.assertRaisesRegex(GateError, "could not read"):
            read_json(self.root / "missing.json", "doc")


class GateBoundaryTests(Workspace):
    def test_score_and_result_readers(self):
        with self.assertRaisesRegex(GateError, "missing its scores list"):
            load_scores(self.write("scores.json", {"scores": {}}))
        with self.assertRaisesRegex(GateError, "invalid evaluation ID"):
            load_scores(self.write("scores.json", {"scores": [{"id": " bad"}]}))
        with self.assertRaisesRegex(GateError, "invalid JSON line"):
            load_results(self.write("results.jsonl", "{\n"))
        self.assertEqual(load_results(self.root / "absent.jsonl"), {})

    def test_cross_system_assumptions_need_the_systems_gate(self):
        policy = self.write(
            "policy.json",
            {
                "version": 2,
                "decisions": {"merge": {"E1": {**OBLIGATION, "assumptions": ["system:a/p@1"]}}},
            },
        )
        request = GateRequest(self.root, policy, "merge", "c", "env", self.root / "logs")
        result = verify_gate(request, TruDagScorer("unused", 1))
        self.assertEqual(result.status, 2)
        self.assertIn("cross-system assumptions", result.diagnostics[0].message)

    def test_unwritable_log_directory_is_incomplete(self):
        policy = self.write("policy.json", {"version": 1, "decisions": {"merge": {"E1": DIGEST}}})
        blocker = self.write("logs", "a file, not a directory")
        request = GateRequest(self.root, policy, "merge", "c", "env", blocker / "nested")
        result = verify_gate(request, TruDagScorer("unused", 1))
        self.assertIn("could not initialize run logs", result.diagnostics[0].message)


class SystemsBoundaryTests(Workspace):
    def plan(self, **overrides):
        system = {
            "workspace": "a",
            "policy": "a.json",
            "decision": "merge",
            "paths": ["src/a"],
            "depends_on": [],
        }
        document = {"version": 1, "global_paths": [], "systems": {"a": system}}
        for key, value in overrides.items():
            if key.startswith("system_"):
                system[key.removeprefix("system_")] = value
            else:
                document[key] = value
        return self.write("plan.json", document)

    def test_invalid_plans(self):
        second = {
            "workspace": "a",
            "policy": "b.json",
            "decision": "merge",
            "paths": [],
            "depends_on": ["a"],
        }
        cycle = {
            "a": {**second, "workspace": "x", "depends_on": ["b"]},
            "b": {**second, "workspace": "y", "depends_on": ["a"]},
        }
        cases = {
            "requires version 1": {"version": 2},
            "at least one system": {"systems": {}},
            "invalid system definition": {"systems": {"A": {}}},
            "requires workspace, policy and decision": {"system_decision": " "},
            "normalized repository-relative": {"system_paths": ["../escape"]},
            "depends_on must list declared systems": {"system_depends_on": ["ghost"]},
            "distinct TSF workspace": {"systems": {"a": {**second, "depends_on": []}, "b": second}},
            "must be acyclic": {"systems": cycle},
        }
        for message, overrides in cases.items():
            with self.subTest(message), self.assertRaisesRegex(GateError, message):
                load_plan(self.plan(**overrides))

    def test_selection_reasons_and_errors(self):
        loaded = load_plan(self.plan(global_paths=["shared"]))
        systems, global_paths = loaded.systems, loaded.global_paths
        self.assertEqual(affected(systems, global_paths, []), (["a"], "empty diff"))
        self.assertEqual(affected(systems, global_paths, ["docs/x"])[1], "unmapped path changed")
        self.assertEqual(affected(systems, global_paths, ["shared/x"])[1], "global path changed")
        request = SystemsRequest(self.plan(), "c", "e", self.root, base="0" * 40)
        with self.assertRaisesRegex(GateError, "supplied together"):
            select_systems(request, systems, global_paths, None, self.root)
        request = SystemsRequest(
            self.plan(), "short", "e", self.root, base="0" * 40, repo=self.root
        )
        with self.assertRaisesRegex(GateError, "full Git commit IDs"):
            select_systems(request, systems, global_paths, None, self.root)
        request = SystemsRequest(self.plan(), "c", "e", self.root, systems=("ghost",))
        with self.assertRaisesRegex(GateError, "unknown systems"):
            select_systems(request, systems, global_paths, None, self.root)


class CriteriaBoundaryTests(Workspace):
    def test_manifest_errors(self):
        cases = {
            "list of objects": '{"checks": 1}',
            "expected `key: value`": "version\n",
            "unexpected indentation": "version: 1\n  stray: x\n",
            "must start with `- `": "checks:\n  id: x\n",
        }
        for message, text in cases.items():
            with self.subTest(message), self.assertRaisesRegex(ValueError, message):
                parse_manifest(text)
        top, checks = parse_manifest(
            "version: 1\nchecks:\n  - id: a\n    proves:\n      - x.SC1\n    lane: 'merge'\n"
        )
        self.assertEqual(checks[0][1], {"id": "a", "proves": ["x.SC1"], "lane": "merge"})
        self.assertEqual(top, {"version": 1})

    def test_manifest_version_and_lock_shape(self):
        self.write("assurance/evidence.yaml", "version: 2\n")
        with self.assertRaisesRegex(ConfigurationError, "version must be 1"):
            scan(Config(root=self.root))
        config = Config(root=self.root)
        self.write("criteria.lock.json", "{")
        with self.assertRaisesRegex(ConfigurationError, "not valid JSON"):
            load_lock(config)
        self.write("criteria.lock.json", {"version": 2})
        with self.assertRaisesRegex(ConfigurationError, "must be"):
            load_lock(config)

    def test_settings_errors(self):
        with self.assertRaisesRegex(ConfigurationError, "cannot read"):
            read_config_values(self.root, Path("missing.json"))
        with self.assertRaisesRegex(ConfigurationError, "JSON object"):
            read_config_values(self.root, self.write("c.json", "[]"))
        with self.assertRaisesRegex(ConfigurationError, "unknown criteria settings"):
            read_config_values(self.root, self.write("c.json", {"color": "red"}))

    def test_selection_and_check_records(self):
        self.write("docs/goals/a.md", "## Success criteria\n\n- **[a.SC1]** Works.\n")
        self.write("tests/test_a.py", "# Criterion: a.SC1\ndef test_a():\n    pass\n")
        config = Config(root=self.root)
        report = scan(config)
        with self.assertRaisesRegex(ConfigurationError, "active criterion"):
            select_test(report, TestSelection("a.SC9", "tests/test_a.py::test_a"))
        with self.assertRaisesRegex(ConfigurationError, "one linked test"):
            select_test(report, TestSelection("a.SC1", "tests/test_a.py::other"))
        check = Check("c1", "gate", "make check", "merge", ("a.SC1",), 1)
        report.checks["c1"] = check
        with self.assertRaisesRegex(ConfigurationError, "cannot read log"):
            record_check(config, report, "c1", "abc", 0, self.root / "missing.log")
        log = self.write("check.log", "ok\n")
        record = record_check(config, report, "c1", "abc", 0, log)
        self.assertEqual(check_result(self.root, config.results, check, "abc"), "pass")
        data = json.loads(record.read_text())
        record.write_text(json.dumps({**data, "exit_code": "0"}))
        self.assertEqual(check_result(self.root, config.results, check, "abc"), "incomplete")


class TsfValidatorBoundaryTests(Workspace):
    def evaluate(self, configuration, receipt=None, **files):
        directory = self.root / "evidence"
        directory.mkdir(exist_ok=True)
        if receipt is not None:
            (directory / "E1.json").write_text(json.dumps(receipt))
        for name, content in files.items():
            (directory / name).write_text(content)
        with patch.dict(os.environ, {"DELIVERY_ASSURANCE_PYTEST_EVIDENCE_DIR": str(directory)}):
            return pytest_evidence(configuration)

    def message(self, result):
        score, warnings = result
        self.assertEqual(score, 0.0)
        return str(warnings[0])

    def test_rejects_unbound_or_mismatched_receipts(self):
        with patch.dict(os.environ, {"DELIVERY_ASSURANCE_PYTEST_EVIDENCE_DIR": ""}):
            self.assertIn("set DELIVERY", self.message(pytest_evidence({"id": "E1"})))
        self.assertIn("invalid pytest evaluation ID", self.message(self.evaluate({"id": " "})))
        base = {"id": "E1", "runner_digest": DIGEST, "artifact": DIGEST}
        cases = {
            "wrong evaluation identity": {**base, "id": "E2"},
            "no valid runner digest": {**base, "runner_digest": "x"},
            "no valid artifact digest": {**base, "artifact": "x"},
            "wrong test identity": {**base, "verification": {"kind": "test", "test": "t2"}},
        }
        for expected, receipt in cases.items():
            with self.subTest(expected):
                result = self.evaluate({"id": "E1", "tests": ["t1"]}, receipt)
                self.assertIn(expected, self.message(result))
        run = {"outcome": "pass", "detail": None, "log_digest": DIGEST, "observation_digest": None}
        receipt = {
            **base,
            "verification": {"kind": "test", "test": "t1"},
            "outcome": "pass",
            "run_count": 1,
            "runs": [run],
        }
        result = self.evaluate({"id": "E1", "tests": ["t1"]}, receipt, **{"pytest.log": "x"})
        self.assertIn("log digest", self.message(result))


class GraphAdapterTests(Workspace):
    def tool(self, body):
        path = self.write("trudag", f"#!{sys.executable}\nimport sys\n{body}\n")
        path.chmod(0o700)
        return str(path)

    def test_graph_commands_fail_explicitly(self):
        with self.assertRaisesRegex(GraphCommandError, "could not start"):
            TruDagGraph(str(self.root / "missing"), self.root).manage("show-item", "X")
        graph = TruDagGraph(self.tool("print('/elsewhere/X.md')"), self.root)
        with self.assertRaisesRegex(GraphCommandError, "refers to another file"):
            graph.item_exists("X")
        graph = TruDagGraph(self.tool("print('A -> B => SUSPECT')"), self.root)
        with self.assertRaisesRegex(GraphCommandError, "review existing link"):
            graph.ensure_link("A", "B")
        graph = TruDagGraph(self.tool("sys.stderr.write('boom\\n'); sys.exit(1)"), self.root)
        with self.assertRaisesRegex(GraphCommandError, "failed: boom"):
            graph.manage("show-item", "X")

    def test_scorer_reports_launch_failure(self):
        scorer = TruDagScorer(str(self.root / "missing"), 5)
        with self.assertRaisesRegex(GateError, "could not run trudag manage lint"):
            scorer.lint(self.root, self.root / "lint.log")


class CliBoundaryTests(Workspace):
    def run_cli(self, argv):
        stderr = io.StringIO()
        with contextlib.redirect_stderr(stderr), contextlib.redirect_stdout(io.StringIO()):
            status = delivery_assurance_main(argv)
        return status, stderr.getvalue()

    def test_missing_trudag_is_incomplete_for_both_gates(self):
        missing = str(self.root / "no-trudag")
        common = ["--candidate", "c", "--environment", "e", "--log-dir", str(self.root)]
        status, stderr = self.run_cli(
            ["--workspace", ".", "--policy", "p", "--decision", "d", *common, "--trudag", missing]
        )
        self.assertEqual((status, "could not find executable" in stderr), (2, True))
        status, stderr = self.run_cli(
            ["systems", "--plan", "p", "--all", *common, "--trudag", missing]
        )
        self.assertEqual((status, "could not find executable" in stderr), (2, True))

    def test_argument_types(self):
        with self.assertRaises(argparse.ArgumentTypeError):
            cli.positive_int("0")
        with self.assertRaises(argparse.ArgumentTypeError):
            cli.nonblank(" ")
        with self.assertRaises(argparse.ArgumentTypeError):
            cli.sha256_digest("sha256:short")


if __name__ == "__main__":
    unittest.main()
