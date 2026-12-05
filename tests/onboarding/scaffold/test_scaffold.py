"""`init` writes starting files the real loaders accept and never overwrites (bead dat-prd.1)."""

import contextlib
import io
import json
import shlex
import tempfile
import unittest
from pathlib import Path

from delivery_assurance.evidence.fingerprint.fingerprint_service import (
    check_fingerprints,
    load_inputs,
)
from delivery_assurance.gating.policy.policy_domain import required_evaluations
from delivery_assurance.gating.system.system_service import load_plan
from delivery_assurance.main import main
from delivery_assurance.platform.documents import GateError
from delivery_assurance.traceability.criterion.criterion_service import Config, criteria_config
from delivery_assurance.traceability.graph.graph_service import load_generation_policy

FILES = ("policy.json", "inputs.json", "criteria.json")


class ScaffoldTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name) / "repo"
        self.root.mkdir()

    def run_init(self, *argv):
        stdout, stderr = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(stdout), contextlib.redirect_stderr(stderr):
            try:
                status = main(["init", "--root", str(self.root), *argv])
            except SystemExit as exit_:
                status = exit_.code
        return status, stdout.getvalue(), stderr.getvalue()

    def test_default_files_load_through_the_real_loaders(self):
        status, stdout, stderr = self.run_init()
        self.assertEqual((status, stderr), (0, ""))
        directory = self.root / "assurance"
        for name in FILES:
            self.assertIn(f"created {directory / name}\n", stdout)
        self.assertFalse((directory / "plan.json").exists())
        policy = directory / "policy.json"
        self.assertEqual(load_generation_policy(policy), {"version": 1, "decisions": {"merge": {}}})
        manifest = load_inputs(directory / "inputs.json")
        self.assertEqual(manifest.root, self.root.resolve())
        self.assertEqual(manifest.evaluations, {})
        report = check_fingerprints(policy, manifest)
        self.assertEqual((report.stale, report.unused), ([], []))
        config = criteria_config(self.root, Path("assurance/criteria.json"))
        self.assertEqual(config, Config(root=self.root.resolve()))

    def test_starting_decision_stays_blocking_until_an_evaluation_is_added(self):
        self.run_init()
        with self.assertRaisesRegex(GateError, "declare required evaluation IDs"):
            required_evaluations(self.root / "assurance" / "policy.json", "merge")

    def test_custom_directory_and_decision(self):
        status, stdout, _ = self.run_init("--dir", "gates/assurance", "--decision", "release")
        self.assertEqual(status, 0)
        directory = self.root / "gates" / "assurance"
        self.assertEqual(load_inputs(directory / "inputs.json").root, self.root.resolve())
        policy = json.loads((directory / "policy.json").read_text())
        self.assertEqual(policy["decisions"], {"release": {}})
        self.assertIn("--config gates/assurance/criteria.json", stdout)
        self.assertIn("--decision release", stdout)

    def test_refuses_to_overwrite_and_writes_nothing(self):
        directory = self.root / "assurance"
        directory.mkdir()
        (directory / "criteria.json").write_text("mine\n")
        status, stdout, stderr = self.run_init()
        self.assertEqual((status, stdout), (2, ""))
        self.assertIn(f"{directory / 'criteria.json'} already exists", stderr)
        self.assertEqual((directory / "criteria.json").read_text(), "mine\n")
        self.assertFalse((directory / "policy.json").exists())
        self.assertFalse((directory / "inputs.json").exists())

    def test_refuses_a_dangling_symlink(self):
        directory = self.root / "assurance"
        directory.mkdir()
        (directory / "policy.json").symlink_to(self.root / "elsewhere.json")
        status, _, stderr = self.run_init()
        self.assertEqual(status, 2)
        self.assertIn("policy.json already exists", stderr)
        self.assertFalse((self.root / "elsewhere.json").exists())

    def test_second_run_refuses(self):
        self.assertEqual(self.run_init()[0], 0)
        before = (self.root / "assurance" / "policy.json").read_bytes()
        status, _, stderr = self.run_init()
        self.assertEqual(status, 2)
        self.assertIn("refusing to overwrite", stderr)
        self.assertEqual((self.root / "assurance" / "policy.json").read_bytes(), before)

    def test_system_plan_loads(self):
        status, stdout, _ = self.run_init("--system", "api", "--paths", "src/api", "docs/api")
        self.assertEqual(status, 0)
        directory = self.root / "assurance"
        self.assertIn(f"created {directory / 'plan.json'}\n", stdout)
        plan = load_plan(directory / "plan.json")
        system = plan.systems["api"]
        self.assertEqual(system["workspace"], (directory / "tsf").resolve())
        self.assertEqual(system["policy"], (directory / "policy.json").resolve())
        self.assertEqual(system["inputs"], (directory / "inputs.json").resolve())
        self.assertEqual((system["decision"], system["paths"]), ("merge", ["src/api", "docs/api"]))
        self.assertEqual((plan.global_paths, system["depends_on"]), ([], []))
        self.assertIn(f"--plan {directory / 'plan.json'} --system api", stdout)

    def test_invalid_plan_is_refused_before_anything_is_written(self):
        for argv in (["--system", "API", "--paths", "src"], ["--system", "api", "--paths", "../x"]):
            with self.subTest(argv):
                status, _, stderr = self.run_init(*argv)
                self.assertEqual(status, 2)
                self.assertIn("delivery-assurance init:", stderr)
                self.assertFalse((self.root / "assurance").exists())

    def test_system_and_paths_go_together(self):
        for argv in (["--system", "api"], ["--paths", "src"], ["--system", "api", "--paths"]):
            with self.subTest(argv):
                self.assertEqual(self.run_init(*argv)[0], 2)
                self.assertFalse((self.root / "assurance").exists())

    def test_blank_decision_is_refused(self):
        self.assertEqual(self.run_init("--decision", " ")[0], 2)
        self.assertFalse((self.root / "assurance").exists())

    def test_next_steps_name_the_chosen_paths(self):
        _, stdout, _ = self.run_init()
        directory = self.root / "assurance"
        steps = stdout.split("Next steps:\n", 1)[1]
        workspace = directory / "tsf"
        self.assertIn(
            f"mkdir -p {workspace} && (cd {workspace} && git init -q && trudag init)", steps
        )
        self.assertIn(
            f"delivery-assurance criteria --root {self.root} --config assurance/criteria.json "
            "--write-lock",
            steps,
        )
        self.assertIn(f'--emit-tsf {workspace} --from-test "$CRITERION" "$TEST"', steps)
        self.assertIn(f"decisions.merge in {directory / 'policy.json'}", steps)
        self.assertIn(
            f"pytest-evidence init --root {self.root} --output {directory / 'runner.json'}", steps
        )
        self.assertIn(
            f"doctor --workspace {workspace} --policy {directory / 'policy.json'} "
            f"--decision merge --inputs {directory / 'inputs.json'}",
            steps,
        )

    def test_next_steps_quote_paths_for_the_shell(self):
        self.root = self.root.parent / "my repo"
        self.root.mkdir()
        _, stdout, _ = self.run_init()
        line = next(line for line in stdout.splitlines() if "--write-lock" in line)
        words = shlex.split(line)
        self.assertEqual(words[words.index("--root") + 1], str(self.root))


if __name__ == "__main__":
    unittest.main()
