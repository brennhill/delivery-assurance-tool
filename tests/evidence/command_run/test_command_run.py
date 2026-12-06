"""Generic command evidence for non-pytest stacks and its TruDAG validator (dat-prd.5).

``evidence run`` runs a command without a shell, records its exit status, log digest, artifact
digest and an optional JUnit testcase outcome; ``command_evidence`` accepts only an intact,
correctly scoped record.
"""

import contextlib
import io
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from delivery_assurance.evidence.command_run.command_run_domain import command_verdict
from delivery_assurance.evidence.command_run.command_run_service import COMMAND_EVIDENCE_DIR
from delivery_assurance.evidence.command_run.command_run_validator import command_evidence
from delivery_assurance.main import main
from delivery_assurance.platform.digests import file_digest
from delivery_assurance.platform.documents import RESULTS_FILE

IDENT = "EVAL-UI_SC1"
FINGERPRINT = "sha256:" + "f" * 64
JUNIT = """<testsuites><testsuite name="ui">
<testcase classname="ui.cart" name="adds item"/>
<testcase classname="ui.cart" name="removes item"><failure message="no"/></testcase>
<testcase classname="ui.cart" name="skips item"><skipped/></testcase>
<testcase classname="ui.cart" name="errors item"><error message="boom"/></testcase>
<testcase classname="ui.a" name="twice"/><testcase classname="ui.b" name="twice"/>
</testsuite></testsuites>
"""


class CommandRunTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.artifact = self.root / "app.tar"
        self.artifact.write_bytes(b"release")
        self.candidate = file_digest(self.artifact)
        self.output = self.root / "evidence"
        self.report = self.root / "junit.xml"

    def python(self, code):
        return [sys.executable, "-c", code]

    def run_cli(self, command, *options, evaluation=IDENT, candidate=None):
        argv = [
            "evidence",
            "run",
            "--evaluation",
            evaluation,
            "--artifact",
            str(self.artifact),
            "--candidate",
            candidate or self.candidate,
            "--environment",
            "ci-linux",
            "--output",
            str(self.output),
            *options,
            "--",
            *command,
        ]
        stdout, stderr = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(stdout), contextlib.redirect_stderr(stderr):
            status = main(argv)
        return status, stdout.getvalue().strip(), stderr.getvalue()

    def produce(self, command, *options):
        status, out, err = self.run_cli(command, *options)
        self.assertEqual(status, 0, err)
        directory = Path(out)
        return directory, json.loads((directory / f"{IDENT}.json").read_text())

    def junit_command(self, exit_code=0):
        return self.python(
            f"import pathlib, sys; pathlib.Path({str(self.report)!r}).write_text({JUNIT!r}); "
            f"sys.exit({exit_code})"
        )

    def validate(self, directory, **configuration):
        config = {"id": IDENT, "command": None, "fingerprint": FINGERPRINT, **configuration}
        results = self.root / "results.jsonl"
        results.unlink(missing_ok=True)
        with patch.dict(
            os.environ, {COMMAND_EVIDENCE_DIR: str(directory), RESULTS_FILE: str(results)}
        ):
            score, warnings = command_evidence(config)
        rows = (
            [json.loads(line) for line in results.read_text().splitlines()]
            if results.exists()
            else []
        )
        return score, [str(w) for w in warnings], rows

    def test_exit_zero_passes_and_the_validator_writes_the_scoped_result(self):
        command = self.python("print('ok')")
        directory, record = self.produce(command)
        self.assertEqual((record["outcome"], record["exit_code"]), ("pass", 0))
        self.assertEqual(record["command"], command)
        self.assertEqual(record["artifact"], self.candidate)
        self.assertEqual(record["log_digest"], file_digest(directory / "command.log"))
        self.assertIn("ok", (directory / "command.log").read_text())
        score, warnings, rows = self.validate(directory, command=command)
        self.assertEqual((score, warnings), (1.0, []))
        (row,) = rows
        self.assertEqual(
            {key: row[key] for key in ("id", "candidate", "fingerprint", "environment", "outcome")},
            {
                "id": IDENT,
                "candidate": self.candidate,
                "fingerprint": FINGERPRINT,
                "environment": "ci-linux",
                "outcome": "pass",
            },
        )
        self.assertEqual(row["evidence"], str(directory.resolve() / f"{IDENT}.json"))

    def test_command_receives_the_artifact_path(self):
        command = self.python(
            "import os, sys; sys.exit(0 if os.environ['DELIVERY_ASSURANCE_TEST_ARTIFACT'] "
            f"== {str(self.artifact.resolve())!r} else 4)"
        )
        self.assertEqual(self.produce(command)[1]["outcome"], "pass")

    def test_nonzero_exit_fails(self):
        command = self.python("import sys; sys.exit(3)")
        directory, record = self.produce(command)
        self.assertEqual(
            (record["outcome"], record["exit_code"], record["detail"]),
            ("fail", 3, "the command exited 3"),
        )
        score, warnings, rows = self.validate(directory, command=command)
        self.assertEqual((score, warnings, rows[0]["outcome"]), (0.0, [], "fail"))

    def test_timeout_and_launch_failure_are_incomplete(self):
        command = self.python("import time; time.sleep(30)")
        directory, record = self.produce(command, "--timeout", "1")
        self.assertEqual(
            (record["outcome"], record["exit_code"], record["status"]),
            ("incomplete", None, "timed out"),
        )
        self.assertIn("command incomplete", (directory / "command.log").read_text())
        self.assertEqual(self.validate(directory, command=command)[2][0]["outcome"], "incomplete")
        missing = [str(self.root / "no-such-tool")]
        _, record = self.produce(missing)
        self.assertEqual((record["outcome"], record["status"]), ("incomplete", "could not start"))

    def test_junit_testcase_decides_the_outcome(self):
        cases = {
            "adds item": ("pass", "passed"),
            "ui.cart.adds item": ("pass", "passed"),
            "removes item": ("fail", "failure"),
            "skips item": ("incomplete", "skipped"),
            "errors item": ("incomplete", "error"),
            "absent item": ("incomplete", "missing"),
            "twice": ("incomplete", "unreadable"),
        }
        for testcase, (outcome, observed) in cases.items():
            with self.subTest(testcase):
                options = ("--junit", str(self.report), "--testcase", testcase)
                command = self.junit_command(exit_code=1)
                directory, record = self.produce(command, *options)
                self.assertEqual(
                    (record["outcome"], record["junit"]["outcome"]), (outcome, observed)
                )
                score, warnings, rows = self.validate(directory, command=command, testcase=testcase)
                self.assertEqual((warnings, rows[0]["outcome"]), ([], outcome))
                self.assertEqual(score, float(outcome == "pass"))

    def test_missing_or_malformed_report_is_incomplete(self):
        options = ("--junit", str(self.report), "--testcase", "adds item")
        _, record = self.produce(self.python("pass"), *options)
        self.assertEqual((record["outcome"], record["junit"]["outcome"]), ("incomplete", "missing"))
        self.report.write_text("<testsuite><testcase")
        directory, record = self.produce(self.python("pass"), *options)
        self.assertEqual(record["junit"]["outcome"], "unreadable")
        self.assertIn("JUnit report unreadable", (directory / "command.log").read_text())

    def test_invalid_requests_produce_no_evidence(self):
        cases = [
            (self.run_cli(self.python("pass"), "--junit", str(self.report)), "together"),
            (self.run_cli(self.python("pass"), evaluation="bad id"), "invalid evaluation ID"),
            (self.run_cli(self.python("pass"), candidate="sha256:" + "0" * 64), "candidate"),
            (self.run_cli([]), "give the command after --"),
        ]
        for (status, out, err), message in cases:
            with self.subTest(message):
                self.assertEqual((status, out), (2, ""))
                self.assertIn(message, err)
        stderr = io.StringIO()
        with contextlib.redirect_stderr(stderr):
            self.assertEqual(main(["evidence", "--evaluation", IDENT]), 2)
        self.assertIn("usage: delivery-assurance evidence run", stderr.getvalue())
        self.assertFalse(any(self.output.glob("*/*.json")))
        stdout = io.StringIO()
        with contextlib.redirect_stdout(stdout):
            self.assertEqual(main(["evidence", "--help"]), 0)
        self.assertIn("--evaluation", stdout.getvalue())

    def test_artifact_change_during_the_run_is_an_error(self):
        command = self.python(f"open({str(self.artifact)!r}, 'ab').write(b'x')")
        status, _, err = self.run_cli(command)
        self.assertEqual(status, 2)
        self.assertIn("release artifact changed during verification", err)

    def test_validator_rejects_tampering_and_wrong_scope(self):
        options = ("--junit", str(self.report), "--testcase", "adds item")
        command = self.junit_command()
        directory, _ = self.produce(command, *options)
        good = {"command": command, "testcase": "adds item"}
        self.assertEqual(self.validate(directory, **good)[0], 1.0)
        record_path = directory / f"{IDENT}.json"
        original = record_path.read_text()

        def rejected(message, **configuration):
            score, warnings, rows = self.validate(directory, **{**good, **configuration})
            self.assertEqual((score, rows), (0.0, []))
            self.assertIn(message, " ".join(warnings))

        rejected("no command evidence for EVAL-OTHER", id="EVAL-OTHER")
        rejected("ran another command", command=[*command, "extra"])
        rejected("wrong JUnit testcase", testcase="removes item")
        rejected("SHA-256 fingerprint", fingerprint="sha256:short")
        rejected("invalid command evaluation ID", id="bad id")
        rejected("nonempty command argument list", command=[])
        record_path.write_text(original.replace(f'"id": "{IDENT}"', '"id": "EVAL-OTHER"'))
        rejected("wrong evaluation identity")
        record_path.write_text(original.replace('"outcome": "pass"', '"outcome": "fail"', 1))
        rejected("outcome disagrees with its observations")
        record_path.write_text(original.replace('"exit_code": 0', '"exit_code": "0"'))
        rejected("invalid exit code")
        record_path.write_text(original)
        report = directory / "junit.xml"
        junit = report.read_text()
        report.write_text(
            junit.replace('name="adds item"/>', 'name="adds item"><failure/></testcase>')
        )
        rejected("JUnit report digest does not match")
        report.write_text(junit)
        log = directory / "command.log"
        log.write_text(log.read_text() + "tampered\n")
        rejected("command log digest does not match")

    def test_validator_requires_the_environment_variable(self):
        with patch.dict(os.environ, {}, clear=True):
            score, warnings = command_evidence(
                {"id": IDENT, "command": ["x"], "fingerprint": FINGERPRINT}
            )
        self.assertEqual(score, 0.0)
        self.assertIn(f"set {COMMAND_EVIDENCE_DIR}", str(warnings[0]))

    def test_validator_picks_one_run_per_evaluation_from_the_output_parent(self):
        command = self.python("pass")
        self.produce(command)
        self.assertEqual(self.validate(self.output, command=command)[0], 1.0)
        self.produce(command)
        score, warnings, _ = self.validate(self.output, command=command)
        self.assertEqual(score, 0.0)
        self.assertIn(f"holds 2 command runs for {IDENT}", warnings[0])

    def test_verdict_boundaries(self):
        cases = [
            ((False, 0, None), "incomplete"),
            ((True, None, None), "incomplete"),
            ((True, 0, None), "pass"),
            ((True, 1, None), "fail"),
            ((True, -1, None), "fail"),
            ((True, 1, "passed"), "pass"),
            ((True, 0, "failure"), "fail"),
            ((True, 0, "skipped"), "incomplete"),
            ((False, 0, "passed"), "incomplete"),
        ]
        for (completed, code, testcase), outcome in cases:
            with self.subTest(completed=completed, code=code, testcase=testcase):
                verdict, _ = command_verdict(
                    is_completed=completed, exit_code=code, testcase_outcome=testcase
                )
                self.assertEqual(verdict, outcome)


if __name__ == "__main__":
    unittest.main()
