"""Verify selection against real Git diffs and count actual gate subprocesses."""

import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from delivery_assurance.gating.policy.policy_domain import obligation_fingerprint
from tests.gating.gate.test_gate import ENVIRONMENT, FINGERPRINT, TOOL, receipt, score


class SystemsCase(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.repo = self.root / "application"
        self.repo.mkdir()
        self.git("init", "-q")
        self.commit("base")
        self.base = self.git("rev-parse", "HEAD")
        self.tool = self.root / "trudag"
        self.tool.write_text(f"#!{sys.executable}\n{TOOL}")
        self.tool.chmod(0o700)
        self.plan = self.root / "plan.json"
        self.definition = {"version": 1, "global_paths": ["shared"], "systems": {}}
        for name, dependencies in (
            ("billing", []),
            ("checkout", ["billing"]),
            ("reports", ["checkout"]),
            ("media", []),
        ):
            workspace = self.root / name
            workspace.mkdir()
            self.git("init", "-q", cwd=workspace)
            ident = f"{name}-eval"
            policy = workspace / "policy.json"
            policy.write_text(
                json.dumps({"version": 1, "decisions": {"merge": {ident: FINGERPRINT}}})
            )
            self.definition["systems"][name] = {
                "workspace": name,
                "policy": f"{name}/policy.json",
                "decision": "merge",
                "paths": [f"src/{name}"],
                "depends_on": dependencies,
            }

    def git(self, *args, cwd=None):
        return subprocess.run(
            ["git", *args], cwd=cwd or self.repo, check=True, capture_output=True, text=True
        ).stdout.strip()

    def commit(self, message):
        self.git("add", "-A")
        self.git(
            "-c",
            "user.name=Test",
            "-c",
            "user.email=test@example.invalid",
            "-c",
            "commit.gpgsign=false",
            "commit",
            "--allow-empty",
            "-qm",
            message,
        )

    def change(self, path):
        target = self.repo / path
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text("changed\n")
        self.commit(path)

    def run_gate(self, *mode, outcomes=None):
        candidate = self.git("rev-parse", "HEAD")
        for name in self.definition["systems"]:
            ident = f"{name}-eval"
            outcome = (outcomes or {}).get(name, "pass")
            policy = json.loads((self.root / name / "policy.json").read_text())
            entry = policy["decisions"]["merge"][ident]
            fingerprint = obligation_fingerprint(ident, entry) if isinstance(entry, dict) else entry
            witness = receipt(ident, outcome, candidate=candidate, fingerprint=fingerprint)
            fixture = {
                "dump": json.dumps({"scores": [score(ident, int(outcome == "pass"))]}),
                "results": json.dumps(witness) + "\n",
                "lint_exit": 0,
                "score_exit": 0,
            }
            (self.root / name / "fixture.json").write_text(json.dumps(fixture))
        self.plan.write_text(json.dumps(self.definition))
        self.logs = Path(tempfile.mkdtemp(dir=self.root))
        return subprocess.run(
            [
                sys.executable,
                "-m",
                "delivery_assurance",
                "systems",
                "--plan",
                str(self.plan),
                "--candidate",
                candidate,
                "--environment",
                ENVIRONMENT,
                "--trudag",
                str(self.tool),
                "--log-dir",
                str(self.logs),
                *mode,
            ],
            capture_output=True,
            text=True,
            check=False,
        )

    def assert_executed(self, names):
        (run,) = self.logs.iterdir()
        selection = json.loads((run / "selection.json").read_text())
        self.assertEqual(selection["systems"], names)
        self.assertEqual(
            sorted(path.parent.parent.name for path in run.glob("*/*/score.log")), names
        )
        self.assertEqual(
            sorted(path.parent.parent.name for path in run.glob("*/*/lint.log")), names
        )


class SystemsTests(SystemsCase):
    def test_changed_system_and_transitive_consumers_run_independent_graph_is_skipped(self):
        self.change("src/billing/settle.py")
        result = self.run_gate(
            "--repo", str(self.repo), "--base", self.base, outcomes={"media": "fail"}
        )
        self.assertEqual((result.returncode, result.stdout, result.stderr), (0, "", ""))
        self.assert_executed(["billing", "checkout", "reports"])

    def test_manual_scope_and_whole_application(self):
        partial = self.run_gate("--system", "media", outcomes={"billing": "fail"})
        self.assertEqual((partial.returncode, partial.stdout, partial.stderr), (0, "", ""))
        self.assert_executed(["media"])
        whole = self.run_gate("--all", outcomes={"billing": "fail", "media": "skipped"})
        self.assertEqual((whole.returncode, whole.stdout), (1, ""))
        self.assertIn("billing/billing-eval contradiction", whole.stderr)
        self.assertIn("media/media-eval incomplete", whole.stderr)
        self.assert_executed(["billing", "checkout", "media", "reports"])

    def test_global_and_unmapped_paths_verify_every_system(self):
        for path in ("shared/config.toml", "src/billing-extra/file.py"):
            with self.subTest(path=path):
                base = self.git("rev-parse", "HEAD")
                self.change(path)
                result = self.run_gate("--repo", str(self.repo), "--base", base)
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assert_executed(["billing", "checkout", "media", "reports"])

    def test_moved_file_uses_both_owners(self):
        self.change("src/reports/summary.py")
        base = self.git("rev-parse", "HEAD")
        destination = self.repo / "src/media/summary.py"
        destination.parent.mkdir(parents=True)
        (self.repo / "src/reports/summary.py").rename(destination)
        self.commit("move")
        result = self.run_gate("--repo", str(self.repo), "--base", base)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assert_executed(["media", "reports"])

    def test_invalid_scope_cannot_run(self):
        self.definition["systems"]["billing"]["depends_on"].append("reports")
        result = self.run_gate("--system", "media")
        self.assertEqual(result.returncode, 2)
        self.assertIn("acyclic", result.stderr)
        self.assertFalse(list(self.logs.iterdir()))

    def write_obligation(self, system, property_ref, assumptions):
        obligation = {
            "property": property_ref,
            "assumptions": assumptions,
            "subject": f"{system}@1",
            "verifier": "contract-check@1",
            "configuration": FINGERPRINT,
            "evaluation": FINGERPRINT,
        }
        policy = {"version": 2, "decisions": {"merge": {f"{system}-eval": obligation}}}
        (self.root / system / "policy.json").write_text(json.dumps(policy))

    def test_selected_consumer_requires_matching_producer_evidence(self):
        self.write_obligation(
            "checkout", "order-atomicity@1", ["system:billing/charge-atomicity@1"]
        )
        self.write_obligation("billing", "charge-atomicity@1", [])
        result = self.run_gate("--system", "checkout")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assert_executed(["billing", "checkout"])

        result = self.run_gate("--system", "checkout", outcomes={"billing": "fail"})
        self.assertEqual(result.returncode, 1, result.stderr)
        self.assertIn("billing/billing-eval contradiction", result.stderr)

        self.write_obligation("billing", "charge-atomicity@2", [])
        self.change("src/billing/contract.md")
        result = self.run_gate("--repo", str(self.repo), "--base", self.base)
        self.assertEqual(result.returncode, 2, result.stderr)
        self.assertIn("checkout/@gate incomplete", result.stderr)
        self.assertIn("lacks a required guarantee", result.stderr)
        self.assert_executed(["billing", "checkout", "reports"])

    def test_ordinary_subdirectory_does_not_run_its_parent_graph(self):
        self.definition["systems"]["media"]["workspace"] = "billing/child"
        (self.root / "billing/child").mkdir()
        result = self.run_gate("--system", "media")
        self.assertEqual(result.returncode, 2)
        self.assertIn("independent TSF Git root", result.stderr)
        self.assertFalse(list(self.logs.glob("**/lint.log")))


class CoverageTests(SystemsCase):
    """Affected runs record changed paths that no guarantee covers; plans may require coverage."""

    def declare_inputs(self, name, paths):
        manifest = self.root / name / "inputs.json"
        evaluations = {f"{name}-eval": {"fingerprint": paths}} if paths else {}
        manifest.write_text(
            json.dumps({"version": 1, "root": "../application", "evaluations": evaluations})
        )
        self.definition["systems"][name]["inputs"] = f"{name}/inputs.json"
        for path in paths:
            target = self.repo / path
            if not target.suffix:
                target = target / "keep.txt"
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text("covered\n")
        self.commit(f"inputs {name}")
        self.base = self.git("rev-parse", "HEAD")

    def coverage_report(self):
        (run,) = self.logs.iterdir()
        return json.loads((run / "coverage.json").read_text())

    def test_records_gaps_without_changing_a_passing_decision(self):
        self.declare_inputs("billing", ["src/billing/settle.py"])
        self.change("src/billing/settle.py")
        self.change("src/billing/refund.py")
        self.change("src/checkout/cart.py")
        result = self.run_gate("--repo", str(self.repo), "--base", self.base)
        self.assertEqual((result.returncode, result.stderr), (0, ""))
        self.assertEqual(
            self.coverage_report(),
            {
                "unowned": [],
                "uncovered": {"billing": ["src/billing/refund.py"]},
                "unassessed": ["checkout"],
            },
        )

    def test_plan_can_require_coverage(self):
        self.declare_inputs("billing", ["src/billing/settle.py"])
        self.declare_inputs("checkout", ["src/checkout"])
        self.definition["require_coverage"] = True
        self.change("src/checkout/cart.py")
        self.assertEqual(self.run_gate("--repo", str(self.repo), "--base", self.base).returncode, 0)
        self.change("src/billing/refund.py")
        self.change("docs/notes.md")
        result = self.run_gate("--repo", str(self.repo), "--base", self.base)
        self.assertEqual(result.returncode, 2)
        self.assertIn(
            "@gate incomplete - changed path docs/notes.md has no owning system", result.stderr
        )
        self.assertIn(
            "billing/@gate incomplete - changed path src/billing/refund.py is outside",
            result.stderr,
        )
        self.assertNotIn("checkout/@gate", result.stderr)
