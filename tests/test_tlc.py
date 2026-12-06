"""A TLC evaluation only passes when the pinned checker completes."""

from contextlib import redirect_stderr, redirect_stdout
from io import StringIO
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from delivery_assurance import main


class TlcTests(unittest.TestCase):
    def test_cli_classifies_results(self):
        for native, status, verdict in (
            (0, 0, "pass"), (12, 1, "contradiction"), (75, 2, "incomplete"),
            (None, 2, "incomplete"),
        ):
            with self.subTest(native=native), patch(
                "delivery_assurance_tlc.run", return_value=(Path("tlc.log"), native)
            ), redirect_stdout(StringIO()) as out, redirect_stderr(StringIO()) as err:
                self.assertEqual(main([
                    "tlc", "--model", "Cascade.tla", "--config", "Cascade.cfg",
                    "--jar", "tlc.jar", "--log-dir", "logs",
                ]), status)
                self.assertIn(f"Cascade.tla {verdict}", out.getvalue() + err.getvalue())
                self.assertIn("tlc.log", out.getvalue() + err.getvalue())

    def test_unpinned_jar_is_not_executed(self):
        with tempfile.TemporaryDirectory() as temp, redirect_stderr(StringIO()) as err:
            jar = Path(temp) / "tlc.jar"
            jar.write_bytes(b"not the pinned checker")
            self.assertEqual(main([
                "tlc", "--model", "Cascade.tla", "--config", "Cascade.cfg",
                "--jar", str(jar), "--log-dir", temp,
            ]), 2)
            self.assertIn("digest does not match", err.getvalue())
