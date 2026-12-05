"""`doctor` reports each setup check as ok or a problem with a fix and changes nothing (bead dat-prd.2)."""

import contextlib
import io
import json
import os
import subprocess
import sys
import tempfile
import tomllib
import unittest
from pathlib import Path
from unittest.mock import patch

from delivery_assurance.main import main
from delivery_assurance.onboarding.doctor import doctor_cli, doctor_service
from delivery_assurance.onboarding.doctor.doctor_domain import (
    INSTALL_FIX,
    VALIDATOR_GROUP,
    VALIDATORS,
    is_item_path,
    launcher_interpreter,
    missing_validators,
)
from delivery_assurance.onboarding.doctor.doctor_service import (
    DoctorRequest,
    check_environment,
    check_fingerprints_current,
    check_items,
    check_policy,
    check_runner,
    check_trudag,
    check_validator_plugin,
    check_workspace,
    check_workspace_commit,
    diagnose,
)
from delivery_assurance.onboarding.doctor.gateways.trudag_probe import TruDagProbe
from delivery_assurance.platform.digests import file_digest, input_digest
from delivery_assurance.platform.documents import RESULTS_FILE, GateError
from delivery_assurance.platform.git import GitCli

REPOSITORY = Path(__file__).resolve().parents[3]
FINGERPRINT = "sha256:" + "a" * 64
EVALUATION = "EVAL-1"


class FakeProbe:
    def __init__(self, version="trudag 1.0", entry_points=None, error=None):
        self.version_result = version
        self.entries = dict(VALIDATORS) if entry_points is None else entry_points
        self.error = error
        self.interpreters = []

    def version(self, _executable):
        if isinstance(self.version_result, GateError):
            raise self.version_result
        return self.version_result

    def entry_points(self, interpreter, group):
        self.interpreters.append((interpreter, group))
        if self.error is not None:
            raise self.error
        return self.entries


def git(cwd, *args):
    return subprocess.run(
        ["git", *args], cwd=cwd, check=True, capture_output=True, text=True
    ).stdout.strip()


def commit(cwd):
    git(cwd, "add", "-A")
    git(
        cwd,
        "-c",
        "user.name=Test",
        "-c",
        "user.email=test@example.invalid",
        "-c",
        "commit.gpgsign=false",
        "commit",
        "-qm",
        "graph",
    )


class DoctorTestCase(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.base = Path(temporary.name).resolve()
        self.workspace = self.base / "tsf"
        self.workspace.mkdir()
        (self.workspace / ".dotstop.dot").write_text("digraph G {}\n")
        (self.workspace / f"{EVALUATION}.md").write_text("---\nnormative: true\n---\n\nEval\n")
        git(self.workspace, "init", "-q")
        commit(self.workspace)
        self.policy = self.base / "policy.json"
        self.write_policy({"merge": {EVALUATION: FINGERPRINT}})
        self.trudag = self.script("trudag", "#!/usr/bin/python3\nprint('trudag')\n")
        self.logs = self.base / "logs"
        self.logs.mkdir()

    def write_policy(self, decisions):
        self.policy.write_text(json.dumps({"version": 1, "decisions": decisions}))

    def script(self, name, text):
        path = self.base / name
        path.write_text(text)
        path.chmod(0o755)
        return path

    def request(self, **overrides):
        values = {
            "workspace": self.workspace,
            "policy": self.policy,
            "decision": "merge",
            "trudag": str(self.trudag),
        }
        return DoctorRequest(**{**values, **overrides})


class LauncherTests(unittest.TestCase):
    def test_shebang_interpreters(self):
        cases = {
            "#!/venv/bin/python\nimport x\n": ("/venv/bin/python",),
            "#! /usr/bin/env python3\n": ("/usr/bin/env", "python3"),
            "#!/bin/sh\n'''exec' '/long path/bin/python' \"$0\" \"$@\"\n' '''\n": (
                "/long path/bin/python",
            ),
            "#!/bin/sh\necho hi\n": ("/bin/sh",),
        }
        for head, expected in cases.items():
            with self.subTest(head):
                self.assertEqual(launcher_interpreter(head), expected)

    def test_heads_without_an_interpreter(self):
        for head in ("", "\x7fELF", "#!\n", "#!   \n", "import x\n#!/usr/bin/python\n"):
            with self.subTest(head):
                self.assertIsNone(launcher_interpreter(head))

    def test_unbalanced_exec_line_is_unreadable(self):
        self.assertIsNone(launcher_interpreter("#!/bin/sh\n'''exec' '/bad \"$0\" \"$@\"\n"))

    def test_validator_entry_point_must_name_this_module(self):
        self.assertEqual(missing_validators({**VALIDATORS, "other": "x"}), [])
        foreign = {**VALIDATORS, "delivery_assurance": "elsewhere"}
        self.assertEqual(missing_validators(foreign), ["delivery_assurance"])
        self.assertEqual(missing_validators({}), list(VALIDATORS))

    def test_constants_match_the_declared_entry_point(self):
        with (REPOSITORY / "pyproject.toml").open("rb") as stream:
            project = tomllib.load(stream)["project"]
        self.assertEqual(project["entry-points"][VALIDATOR_GROUP], dict(VALIDATORS))

    def test_item_paths(self):
        self.assertTrue(is_item_path("tsf/EVAL-1.md"))
        self.assertTrue(is_item_path("tsf/.dotstop.dot"))
        self.assertFalse(is_item_path("tsf/notes.txt"))


class TrudagCheckTests(DoctorTestCase):
    def test_ok(self):
        result, executable = check_trudag(FakeProbe(version="trudag, version 2"), str(self.trudag))
        self.assertTrue(result.is_ok)
        self.assertEqual(executable, str(self.trudag))
        self.assertIn("trudag, version 2", result.detail)

    def test_unresolved_executable(self):
        result, executable = check_trudag(FakeProbe(), str(self.base / "missing"))
        self.assertIsNone(executable)
        self.assertFalse(result.is_ok)
        self.assertIn("--trudag", result.fix)

    def test_version_failure(self):
        probe = FakeProbe(version=GateError("trudag --version exited 3"))
        result, executable = check_trudag(probe, str(self.trudag))
        self.assertEqual(executable, str(self.trudag))
        self.assertFalse(result.is_ok)
        self.assertIn("exited 3", result.detail)


class ValidatorCheckTests(DoctorTestCase):
    def test_ok_asks_the_shebang_interpreter_for_the_validator_group(self):
        probe = FakeProbe()
        result = check_validator_plugin(probe, str(self.trudag))
        self.assertTrue(result.is_ok, result)
        self.assertEqual(probe.interpreters, [(("/usr/bin/python3",), VALIDATOR_GROUP)])

    def test_missing_or_foreign_entry_point(self):
        for entries in ({}, {**VALIDATORS, "delivery_assurance_command": "elsewhere"}):
            with self.subTest(entries):
                result = check_validator_plugin(FakeProbe(entry_points=entries), str(self.trudag))
                self.assertEqual((result.is_ok, result.fix), (False, INSTALL_FIX))

    def test_unreadable_shebang(self):
        binary = self.base / "binary"
        binary.write_bytes(b"\x7fELF\xff\xfe")
        for path in (binary, self.script("plain", "print('no shebang')\n"), self.base / "gone"):
            with self.subTest(path):
                probe = FakeProbe()
                result = check_validator_plugin(probe, str(path))
                self.assertEqual((result.is_ok, result.fix), (False, INSTALL_FIX))
                self.assertIn("could not read an interpreter", result.detail)
                self.assertEqual(probe.interpreters, [])

    def test_probe_failure(self):
        probe = FakeProbe(error=GateError("/usr/bin/python3 -c exited 1"))
        result = check_validator_plugin(probe, str(self.trudag))
        self.assertEqual((result.is_ok, result.fix), (False, INSTALL_FIX))
        self.assertIn("exited 1", result.detail)


class WorkspaceCheckTests(DoctorTestCase):
    def test_ok(self):
        self.assertTrue(check_workspace(self.workspace).is_ok)
        result = check_workspace_commit(GitCli(10), self.workspace, self.logs)
        self.assertTrue(result.is_ok, result)
        self.assertIn(git(self.workspace, "rev-parse", "HEAD"), result.detail)

    def test_missing_directory_and_graph(self):
        missing = check_workspace(self.base / "absent")
        self.assertFalse(missing.is_ok)
        self.assertIn("trudag init", missing.fix)
        (self.workspace / ".dotstop.dot").unlink()
        no_graph = check_workspace(self.workspace)
        self.assertFalse(no_graph.is_ok)
        self.assertIn(".dotstop.dot", no_graph.detail)

    def test_not_a_repository(self):
        plain = self.base / "plain"
        plain.mkdir()
        with patch.dict(os.environ, {"GIT_CEILING_DIRECTORIES": str(self.base)}):
            result = check_workspace_commit(GitCli(10), plain, self.logs)
        self.assertFalse(result.is_ok)
        self.assertIn("not inside a Git repository", result.detail)

    def test_repository_without_a_commit(self):
        fresh = self.base / "fresh"
        fresh.mkdir()
        git(fresh, "init", "-q")
        result = check_workspace_commit(GitCli(10), fresh, self.logs)
        self.assertFalse(result.is_ok)
        self.assertIn("has no commit", result.detail)

    def test_uncommitted_item_changes(self):
        (self.workspace / f"{EVALUATION}.md").write_text("edited\n")
        (self.workspace / "NEW-1.md").write_text("new\n")
        result = check_workspace_commit(GitCli(10), self.workspace, self.logs)
        self.assertFalse(result.is_ok)
        self.assertIn(f"{EVALUATION}.md, NEW-1.md", result.detail)

    def test_other_uncommitted_files_are_not_item_changes(self):
        (self.workspace / "scratch.log").write_text("noise\n")
        self.assertTrue(check_workspace_commit(GitCli(10), self.workspace, self.logs).is_ok)

    def test_status_failure(self):
        class BrokenStatus:
            def toplevel(self, workspace, _log_dir):
                return workspace

            def head_commit(self, _workspace, _log_dir):
                return "0" * 40

            def uncommitted_paths(self, _workspace, _log_dir):
                raise GateError("could not run git status")

        result = check_workspace_commit(BrokenStatus(), self.workspace, self.logs)
        self.assertFalse(result.is_ok)
        self.assertIn("could not run git status", result.detail)


class PolicyCheckTests(DoctorTestCase):
    def test_ok(self):
        result = check_policy(self.request())
        self.assertTrue(result.is_ok)
        self.assertIn("1 evaluation", result.detail)
        self.assertTrue(check_items(self.request()).is_ok)

    def test_missing_or_empty_decision(self):
        for decisions in ({"release": {EVALUATION: FINGERPRINT}}, {"merge": {}}):
            with self.subTest(decisions):
                self.write_policy(decisions)
                result = check_policy(self.request())
                self.assertFalse(result.is_ok)
                self.assertIn("--from-test", result.fix)
                self.assertIsNone(check_items(self.request()))

    def test_unreadable_policy(self):
        result = check_policy(self.request(policy=self.base / "absent.json"))
        self.assertFalse(result.is_ok)
        self.assertIn("could not read policy", result.detail)

    def test_missing_item_files(self):
        self.write_policy({"merge": {EVALUATION: FINGERPRINT, "EVAL-2": FINGERPRINT}})
        result = check_items(self.request())
        self.assertFalse(result.is_ok)
        self.assertIn("for EVAL-2", result.detail)
        self.assertNotIn(EVALUATION, result.detail)


class EnvironmentCheckTests(DoctorTestCase):
    def test_ok(self):
        self.assertTrue(check_environment({}).is_ok)
        evidence = {"DELIVERY_ASSURANCE_PYTEST_EVIDENCE_DIR": str(self.base)}
        self.assertTrue(check_environment(evidence).is_ok)

    def test_missing_evidence_directories(self):
        missing = str(self.base / "absent")
        for name in ("DELIVERY_ASSURANCE_PYTEST_EVIDENCE_DIR", "DELIVERY_ASSURANCE_OTHER_DIR"):
            for value in (missing, "", str(self.policy)):
                with self.subTest(name=name, value=value):
                    result = check_environment({name: value})
                    self.assertFalse(result.is_ok)
                    self.assertIn(name, result.detail)

    def test_unrelated_variables_are_ignored(self):
        environment = {
            "DELIVERY_ASSURANCE_TEST_ARTIFACT": str(self.base / "absent"),
            "OTHER_DIR": str(self.base / "absent"),
        }
        self.assertTrue(check_environment(environment).is_ok)

    def test_preset_results_file(self):
        result = check_environment({RESULTS_FILE: str(self.base / "results.jsonl")})
        self.assertFalse(result.is_ok)
        self.assertIn(f"{RESULTS_FILE} is preset", result.detail)
        self.assertIn(f"unset {RESULTS_FILE}", result.fix)


class FingerprintCheckTests(DoctorTestCase):
    def setUp(self):
        super().setUp()
        (self.base / "check.py").write_text("assert True\n")
        self.inputs = self.base / "inputs.json"
        self.inputs.write_text(
            json.dumps({"version": 1, "evaluations": {EVALUATION: {"fingerprint": ["check.py"]}}})
        )

    def test_current(self):
        self.write_policy({"merge": {EVALUATION: input_digest(self.base, ("check.py",))}})
        self.assertTrue(check_fingerprints_current(self.policy, self.inputs).is_ok)

    def test_stale_names_entries(self):
        result = check_fingerprints_current(self.policy, self.inputs)
        self.assertFalse(result.is_ok)
        self.assertIn(f"merge/{EVALUATION} fingerprint", result.detail)
        self.assertIn("--write", result.fix)
        self.assertEqual(
            json.loads(self.policy.read_text())["decisions"]["merge"][EVALUATION], FINGERPRINT
        )

    def test_invalid_manifest(self):
        self.inputs.write_text("{}")
        result = check_fingerprints_current(self.policy, self.inputs)
        self.assertFalse(result.is_ok)
        self.assertIn("inputs manifest", result.detail)


class RunnerCheckTests(DoctorTestCase):
    def setUp(self):
        super().setUp()
        python = self.base / "python"
        python.write_text("interpreter\n")
        config = self.base / "pytest.ini"
        config.write_text("[pytest]\n")
        self.runner = self.base / "runner.json"
        self.runner.write_text(
            json.dumps(
                {
                    "python": "python",
                    "config": "pytest.ini",
                    "pytest_version": "9.0",
                    "python_digest": file_digest(python),
                    "configuration_digest": file_digest(config),
                    "toolchain_digest": FINGERPRINT,
                    "harness_digest": FINGERPRINT,
                    "harness_inputs": ["tests"],
                }
            )
        )
        self.digest = file_digest(self.runner)

    def test_ok_with_and_without_digest(self):
        self.assertTrue(check_runner(self.runner, None).is_ok)
        result = check_runner(self.runner, self.digest)
        self.assertTrue(result.is_ok)
        self.assertIn(self.digest, result.detail)

    def test_digest_mismatch(self):
        result = check_runner(self.runner, FINGERPRINT)
        self.assertFalse(result.is_ok)
        self.assertIn(f"not {FINGERPRINT}", result.detail)

    def test_unloadable(self):
        (self.base / "pytest.ini").write_text("[pytest]\naddopts = -x\n")
        for path in (self.runner, self.base / "absent.json"):
            with self.subTest(path):
                result = check_runner(path, None)
                self.assertFalse(result.is_ok)
                self.assertIn("pytest-evidence init", result.fix)


class DiagnoseTests(DoctorTestCase):
    def test_all_ok(self):
        results = diagnose(self.request(), FakeProbe(), GitCli(10))
        self.assertEqual(
            [result.check for result in results],
            ["trudag", "validator", "workspace", "workspace-git", "policy", "items", "environment"],
        )
        self.assertTrue(all(result.is_ok for result in results), results)

    def test_dependent_checks_are_skipped(self):
        request = self.request(trudag=str(self.base / "missing"), workspace=self.base / "absent")
        checks = [result.check for result in diagnose(request, FakeProbe(), GitCli(10))]
        self.assertNotIn("validator", checks)
        self.assertNotIn("workspace-git", checks)
        self.assertIn("items", checks)


class DoctorCliTests(DoctorTestCase):
    def run_doctor(self, *extra, probe=None, environment=None):
        argv = [
            "doctor",
            "--workspace",
            str(self.workspace),
            "--policy",
            str(self.policy),
            "--decision",
            "merge",
            "--trudag",
            str(self.trudag),
            *extra,
        ]
        stdout, stderr = io.StringIO(), io.StringIO()
        with (
            patch.object(doctor_cli, "trudag_probe", return_value=probe or FakeProbe()),
            patch.dict(os.environ, environment or {}),
            contextlib.redirect_stdout(stdout),
            contextlib.redirect_stderr(stderr),
        ):
            for name in (RESULTS_FILE, "DELIVERY_ASSURANCE_PYTEST_EVIDENCE_DIR"):
                if not environment or name not in environment:
                    os.environ.pop(name, None)
            try:
                status = main(argv)
            except SystemExit as exit_:
                status = exit_.code
        return status, stdout.getvalue(), stderr.getvalue()

    def snapshot(self):
        return {
            path: path.read_bytes()
            for path in sorted(self.base.rglob("*"))
            if path.is_file() and self.logs not in path.parents
        }

    def test_exit_zero_when_every_check_is_ok(self):
        status, stdout, stderr = self.run_doctor()
        self.assertEqual((status, stdout), (0, ""))
        lines = stderr.splitlines()
        self.assertEqual(len(lines), 7)
        self.assertTrue(all(line.startswith("ok ") and " - " in line for line in lines), lines)

    def test_exit_two_when_any_check_finds_a_problem(self):
        status, _, stderr = self.run_doctor(environment={RESULTS_FILE: "x"})
        self.assertEqual(status, 2)
        line = next(line for line in stderr.splitlines() if line.startswith("problem "))
        self.assertRegex(line, r"^problem environment - .+\. Fix: unset ")

    def test_doctor_changes_nothing(self):
        (self.workspace / f"{EVALUATION}.md").write_text("uncommitted\n")
        before = self.snapshot()
        status, _, _ = self.run_doctor("--runner", str(self.base / "absent.json"))
        self.assertEqual(status, 2)
        self.assertEqual(self.snapshot(), before)

    def test_optional_checks_run_only_when_requested(self):
        _, _, stderr = self.run_doctor()
        self.assertNotIn("fingerprints", stderr)
        self.assertNotIn("runner", stderr)
        _, _, stderr = self.run_doctor(
            "--inputs", str(self.base / "absent.json"), "--runner", str(self.base / "absent.json")
        )
        self.assertIn("problem fingerprints - ", stderr)
        self.assertIn("problem runner - ", stderr)

    def test_argument_errors(self):
        for extra in (
            ["--runner-digest", FINGERPRINT],
            ["--runner-digest", "nope"],
            ["--decision", " "],
        ):
            with self.subTest(extra):
                self.assertEqual(self.run_doctor(*extra)[0], 2)


class TruDagProbeTests(DoctorTestCase):
    def test_version_reads_the_first_line(self):
        trudag = self.script("fake-trudag", "#!/bin/sh\necho\necho 'trudag, version 7'\n")
        self.assertEqual(TruDagProbe(10).version(str(trudag)), "trudag, version 7")

    def test_version_failures(self):
        for body in ("exit 3\n", "true\n"):
            with self.subTest(body):
                trudag = self.script("fake-trudag", f"#!/bin/sh\n{body}")
                with self.assertRaises(GateError):
                    TruDagProbe(10).version(str(trudag))

    def test_entry_points_from_this_interpreter(self):
        listed = TruDagProbe(30).entry_points((sys.executable,), VALIDATOR_GROUP)
        self.assertEqual({name: listed.get(name) for name in VALIDATORS}, dict(VALIDATORS))

    def test_unreadable_entry_point_lists(self):
        for output in ("not json", "[]", '{"a": 1}'):
            with self.subTest(output):
                interpreter = self.script("fake-python", f"#!/bin/sh\necho '{output}'\n")
                with self.assertRaisesRegex(GateError, "unreadable entry point list"):
                    TruDagProbe(10).entry_points((str(interpreter),), VALIDATOR_GROUP)

    def test_oversized_output(self):
        interpreter = self.script("fake-python", "#!/bin/sh\nhead -c 300000 /dev/zero\n")
        with self.assertRaisesRegex(GateError, "exceeds"):
            TruDagProbe(10).entry_points((str(interpreter),), VALIDATOR_GROUP)

    def test_service_constructs_the_gateways(self):
        self.assertIsInstance(doctor_service.trudag_probe(), TruDagProbe)
        self.assertIsInstance(doctor_service.workspace_repository(), GitCli)


if __name__ == "__main__":
    unittest.main()
