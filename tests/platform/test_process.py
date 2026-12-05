"""Shared subprocess execution: streamed logs, timeouts, deadlines, and bounded reads."""

import json
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path

from delivery_assurance.platform.documents import GateError
from delivery_assurance.platform.git import GitCli
from delivery_assurance.platform.process import (
    Deadline,
    OutputTooLargeError,
    ProcessRequest,
    ProcessStatus,
    read_bounded,
    run_process,
)
from tests.gating.gate.test_gate import ENVIRONMENT, TOOL


class ProcessTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)

    def run_python(self, code, timeout=10, deadline=None, **kwargs):
        return run_process(
            ProcessRequest(
                (sys.executable, "-c", code), self.root, self.root / "out.log", timeout, **kwargs
            ),
            deadline or Deadline(None),
        )

    def test_streams_merged_output_and_exit_code(self):
        result = self.run_python(
            "import sys; print('out'); print('err', file=sys.stderr); sys.exit(3)"
        )
        self.assertEqual((result.status, result.exit_code), (ProcessStatus.EXITED, 3))
        self.assertEqual(sorted(result.log.read_text().split()), ["err", "out"])
        self.assertEqual(result.describe("tool"), "tool exited 3")

    def test_separates_stderr_on_request(self):
        result = self.run_python(
            "import sys; print('out'); print('err', file=sys.stderr)",
            stderr_log=self.root / "err.log",
        )
        self.assertTrue(result.succeeded)
        self.assertEqual(result.log.read_text().strip(), "out")
        self.assertEqual((self.root / "err.log").read_text().strip(), "err")

    def test_timeout_stops_the_process_group(self):
        marker = self.root / "child-survived"
        child = self.root / "child.py"
        child.write_text(f"import time\ntime.sleep(2)\nopen({str(marker)!r}, 'w').close()\n")
        code = (
            "import subprocess, sys, time\n"
            f"subprocess.Popen([sys.executable, {str(child)!r}])\n"
            "time.sleep(30)\n"
        )
        start = time.monotonic()
        result = self.run_python(code, timeout=1)
        self.assertEqual(result.status, ProcessStatus.TIMED_OUT)
        self.assertEqual(result.describe("tool"), "tool exceeded 1s")
        self.assertLess(time.monotonic() - start, 10)
        time.sleep(2.5)
        self.assertFalse(marker.exists(), "a child process outlived the timeout")

    def test_deadline_bounds_a_longer_timeout(self):
        result = self.run_python("import time; time.sleep(30)", timeout=60, deadline=Deadline(1))
        self.assertEqual(result.status, ProcessStatus.DEADLINE)
        self.assertEqual(result.describe("tool"), "tool exceeded the command deadline")

    def test_exhausted_deadline_launches_nothing(self):
        deadline = Deadline(0)
        result = self.run_python("open('launched', 'w').close()", deadline=deadline)
        self.assertEqual(result.status, ProcessStatus.DEADLINE)
        self.assertFalse((self.root / "launched").exists())
        self.assertEqual(result.log.read_bytes(), b"")

    def test_launch_failure_is_a_status(self):
        result = run_process(
            ProcessRequest((str(self.root / "missing-tool"),), self.root, self.root / "out.log", 10)
        )
        self.assertEqual(result.status, ProcessStatus.LAUNCH_FAILED)
        self.assertIsNone(result.exit_code)
        self.assertEqual(result.describe("tool"), "tool could not start")

    def test_read_bounded_refuses_oversized_output(self):
        path = self.root / "big"
        path.write_bytes(b"x" * 11)
        self.assertEqual(read_bounded(path, 11), b"x" * 11)
        with self.assertRaises(OutputTooLargeError):
            read_bounded(path, 10)


class GitAdapterTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        subprocess.run(["git", "init", "-q"], cwd=self.root, check=True)

    def test_toplevel_logs_output_under_run_directory(self):
        logs = self.root / "logs"
        logs.mkdir()
        self.assertEqual(GitCli(10).toplevel(self.root, logs), self.root.resolve())
        self.assertTrue((logs / "git-toplevel.log").is_file())

    def test_failure_reports_git_stderr(self):
        logs = self.root / "logs"
        logs.mkdir()
        with self.assertRaisesRegex(GateError, r"could not run git diff .*\(.+\)"):
            GitCli(10).changed_paths(self.root, "0" * 40, "1" * 40, logs)

    def test_missing_git_is_incomplete(self):
        with self.assertRaisesRegex(GateError, "could not run git rev-parse .*could not start"):
            GitCli(10, executable=str(self.root / "no-git")).toplevel(self.root, self.root)


class DeadlineCliTests(unittest.TestCase):
    def test_gate_deadline_stops_a_slow_tool(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            tool = root / "trudag"
            tool.write_text(f"#!{sys.executable}\nimport time\ntime.sleep(30)\n{TOOL}")
            tool.chmod(0o700)
            policy = root / "policy.json"
            policy.write_text(
                json.dumps({"version": 1, "decisions": {"merge": {"E1": "sha256:" + "0" * 64}}})
            )
            start = time.monotonic()
            completed = subprocess.run(
                [
                    sys.executable,
                    "-m",
                    "delivery_assurance",
                    "--workspace",
                    str(root),
                    "--policy",
                    str(policy),
                    "--decision",
                    "merge",
                    "--candidate",
                    "c",
                    "--environment",
                    ENVIRONMENT,
                    "--log-dir",
                    str(root / "logs"),
                    "--trudag",
                    str(tool),
                    "--deadline",
                    "1",
                ],
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertLess(time.monotonic() - start, 15)
            self.assertEqual(completed.returncode, 2)
            self.assertIn("trudag manage lint exceeded the command deadline", completed.stderr)


if __name__ == "__main__":
    unittest.main()
