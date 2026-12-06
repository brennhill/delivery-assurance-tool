"""A TLC evaluation only passes when the pinned checker completes."""

import hashlib
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from io import StringIO
from pathlib import Path
from unittest.mock import patch

from delivery_assurance.main import main

_SERVICE = "delivery_assurance.evidence.tlc_run.tlc_run_service"


class TlcRunTests(unittest.TestCase):
    def setUp(self) -> None:
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        for name in ("Cascade.tla", "Cascade.cfg"):
            (self.root / name).write_text("---- MODULE Cascade ----\n====\n")
        self.jar = self.root / "tlc.jar"
        self.jar.write_bytes(b"checker")
        self.argv = [
            "tlc", "--model", str(self.root / "Cascade.tla"),
            "--config", str(self.root / "Cascade.cfg"),
            "--jar", str(self.jar), "--log-dir", str(self.root / "logs"),
        ]  # fmt: skip

    def test_cli_classifies_results(self) -> None:
        pinned = hashlib.sha256(b"checker").hexdigest()
        for native, status, verdict in (
            (0, 0, "pass"),
            (12, 1, "contradiction"),
            (75, 2, "incomplete"),
            (None, 2, "incomplete"),
        ):
            with (
                self.subTest(native=native),
                patch(f"{_SERVICE}.TLC_SHA256", pinned),
                patch(f"{_SERVICE}.run_tlc", return_value=(Path("tlc.log"), native)),
                redirect_stdout(StringIO()) as out,
                redirect_stderr(StringIO()) as err,
            ):
                self.assertEqual(main(self.argv), status)
                self.assertIn(f"Cascade.tla {verdict}", out.getvalue() + err.getvalue())
                self.assertIn("tlc.log", out.getvalue() + err.getvalue())

    def test_unpinned_jar_is_not_executed(self) -> None:
        with patch(f"{_SERVICE}.run_tlc") as run, redirect_stderr(StringIO()) as err:
            self.assertEqual(main(self.argv), 2)
        self.assertIn("digest does not match", err.getvalue())
        run.assert_not_called()

    def test_checker_runs_with_one_worker_and_records_its_log(self) -> None:
        java = self.root / "java"
        java.write_text('#!/bin/sh\necho checked "$@"\nexit 12\n')
        java.chmod(0o755)
        with (
            patch(f"{_SERVICE}.TLC_SHA256", hashlib.sha256(b"checker").hexdigest()),
            redirect_stderr(StringIO()) as err,
        ):
            self.assertEqual(main([*self.argv, "--java", str(java)]), 1)
        log = next((self.root / "logs").glob("tlc-*/tlc.log")).read_text()
        self.assertIn("tlc2.TLC -noGenerateSpecTE -workers 1", log)
        self.assertIn("exit 12", err.getvalue())
