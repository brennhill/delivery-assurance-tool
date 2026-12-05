"""Generated mutants must reach the policy's kill ratio for the current source (dat-prd.6)."""

import contextlib
import io
import json
import tempfile
import unittest
from fractions import Fraction
from pathlib import Path

from delivery_assurance.evidence.mutation.mutation_domain import file_mutants
from delivery_assurance.evidence.sensitivity.gateways.fault_workspace import GitPatchWorkspace
from delivery_assurance.evidence.sensitivity.sensitivity_domain import (
    GENERATED,
    ReceiptScope,
    check_sensitivity,
    generated_verdict,
)
from delivery_assurance.evidence.sensitivity.sensitivity_service import (
    SensitivityRun,
    produce_receipts,
)
from delivery_assurance.evidence.test_run.gateways.pytest_runner import PytestWorkerRunner
from delivery_assurance.evidence.test_run.test_run_service import Runner
from delivery_assurance.gating.policy.policy_domain import Generate, load_sensitivity
from delivery_assurance.platform.documents import GateError
from tests.evidence.sensitivity.test_sensitivity import FINGERPRINT, IDENT, NODE, TEST, ReceiptTests
from tests.evidence.test_run.test_pytest_adapter import PYTEST_VERSION
from tests.gating.gate.test_gate import GateCase, receipt, score

SUBJECT = (
    "def total(rows):\n    return sum(rows)\n\n\ndef is_large(value):\n    return value > 100\n"
)
SURVIVORS = "src/app.py:6 return-none, src/app.py:6 compare-flip, src/app.py:6 integer-increment"


def policy_document(sensitivity):
    return {"version": 1, "decisions": {"merge": {IDENT: FINGERPRINT}}, "sensitivity": sensitivity}


class GeneratePolicyTests(unittest.TestCase):
    def load(self, generate, **entry):
        with tempfile.TemporaryDirectory() as directory:
            policy = Path(directory) / "policy.json"
            policy.write_text(json.dumps(policy_document({IDENT: {"generate": generate, **entry}})))
            return load_sensitivity(policy)[IDENT]

    def test_valid_entries_and_defaults(self):
        loaded = self.load({"paths": ["src/app.py"], "min_kill_ratio": 0.8})
        self.assertEqual(loaded.generate, Generate(("src/app.py",), Fraction(4, 5), 50))
        self.assertEqual(loaded.faults, ())
        bounds = self.load({"paths": ["a.py", "b/c.py"], "min_kill_ratio": 1, "max_mutants": 500})
        self.assertEqual(bounds.generate, Generate(("a.py", "b/c.py"), Fraction(1), 500))
        smallest = self.load({"paths": ["a.py"], "min_kill_ratio": 0.001, "max_mutants": 1})
        self.assertEqual(smallest.generate, Generate(("a.py",), Fraction(1, 1000), 1))
        both = self.load(
            {"paths": ["a.py"], "min_kill_ratio": 1}, faults=[{"id": "f", "patch": "p"}]
        )
        self.assertEqual(len(both.faults), 1)

    def test_invalid_entries(self):
        cases = [
            ([], "paths and min_kill_ratio"),
            ({"paths": ["a.py"]}, "paths and min_kill_ratio"),
            ({"paths": ["a.py"], "min_kill_ratio": 1, "extra": 1}, "paths and min_kill_ratio"),
            ({"paths": [], "min_kill_ratio": 1}, "repository-relative .py"),
            ({"paths": ["a.txt"], "min_kill_ratio": 1}, "repository-relative .py"),
            ({"paths": ["/a.py"], "min_kill_ratio": 1}, "repository-relative .py"),
            ({"paths": ["../a.py"], "min_kill_ratio": 1}, "repository-relative .py"),
            ({"paths": ["./a.py"], "min_kill_ratio": 1}, "repository-relative .py"),
            ({"paths": ["a\\b.py"], "min_kill_ratio": 1}, "repository-relative .py"),
            ({"paths": ["a.py", "a.py"], "min_kill_ratio": 1}, "repository-relative .py"),
            ({"paths": ["a.py"], "min_kill_ratio": 0}, "above 0 and at most 1"),
            ({"paths": ["a.py"], "min_kill_ratio": 1.01}, "above 0 and at most 1"),
            ({"paths": ["a.py"], "min_kill_ratio": True}, "above 0 and at most 1"),
            ({"paths": ["a.py"], "min_kill_ratio": "0.5"}, "above 0 and at most 1"),
            ({"paths": ["a.py"], "min_kill_ratio": 1, "max_mutants": 0}, "from 1 to 500"),
            ({"paths": ["a.py"], "min_kill_ratio": 1, "max_mutants": 501}, "from 1 to 500"),
            ({"paths": ["a.py"], "min_kill_ratio": 1, "max_mutants": 5.0}, "from 1 to 500"),
        ]
        for generate, message in cases:
            with self.subTest(generate), self.assertRaisesRegex(GateError, message):
                self.load(generate)
        with self.assertRaisesRegex(GateError, "fault list or generate"):
            self.load({"paths": ["a.py"], "min_kill_ratio": 1}, faults=[])


class VerdictTests(unittest.TestCase):
    MUTANTS = tuple(file_mutants("src/app.py", "a = 1\nb = 2\nc = 3\nd = 4\ne = 5\n"))

    def verdict(self, outcomes, minimum):
        named = dict(zip((m.id for m in self.MUTANTS), outcomes, strict=True))
        return generated_verdict(self.MUTANTS, named, minimum)

    def test_kill_ratio_boundaries(self):
        killed = ["detected"] * 4 + ["undetected"]
        self.assertEqual(self.verdict(killed, Fraction(4, 5)), ("detected", None))
        outcome, detail = self.verdict(killed, Fraction(81, 100))
        self.assertEqual(outcome, "undetected")
        self.assertEqual(
            detail, "kill ratio 4/5 is below 0.81; survivors: src/app.py:5 integer-increment"
        )
        self.assertEqual(self.verdict(["detected"] * 5, Fraction(1)), ("detected", None))
        self.assertEqual(self.verdict(["undetected"] * 5, Fraction(1, 1000))[0], "undetected")

    def test_incomplete_mutants_count_against_the_ratio(self):
        outcome, detail = self.verdict(["detected"] * 4 + ["incomplete"], Fraction(1))
        self.assertEqual(outcome, "incomplete")
        self.assertEqual(
            detail, "kill ratio 4/5 is below 1; incomplete: src/app.py:5 integer-increment"
        )

    def test_no_mutants_is_incomplete_and_long_listings_are_truncated(self):
        self.assertEqual(
            generated_verdict((), {}, Fraction(1, 2)),
            ("incomplete", "the generate paths yield no mutants"),
        )
        many = tuple(file_mutants("src/app.py", "".join(f"v{i} = {i}\n" for i in range(25))))
        _, detail = generated_verdict(many, {}, Fraction(1))
        self.assertTrue(detail.endswith("src/app.py:20 integer-increment (+5 more)"), detail)


@unittest.skipUnless(PYTEST_VERSION, "install the project's dev group")
class GeneratedReceiptTests(unittest.TestCase):
    setUp = ReceiptTests.setUp
    approve_harness = ReceiptTests.approve_harness

    def prepare(self, ratio=0.25, **generate):
        (self.root / "src").mkdir(exist_ok=True)
        (self.root / "src" / "app.py").write_text(SUBJECT)
        self.test.write_text(TEST)
        self.approve_harness()
        self.receipts = self.root / "receipts"
        self.write_generate(ratio, **generate)

    def write_generate(self, ratio, paths=("src/app.py",), **entry):
        self.policy = self.root / "policy" / "policy.json"
        self.policy.parent.mkdir(exist_ok=True)
        generate = {"paths": list(paths), "min_kill_ratio": ratio, **entry}
        self.policy.write_text(json.dumps(policy_document({IDENT: {"generate": generate}})))

    def produce(self):
        return produce_receipts(
            SensitivityRun(
                self.root,
                self.policy,
                "merge",
                IDENT,
                NODE,
                self.artifact,
                self.receipts,
                30,
                generate=True,
            ),
            Runner.load(self.spec),
            GitPatchWorkspace(),
            PytestWorkerRunner(),
        )

    def status(self, *, source_root=True, test=NODE):
        root = self.root if source_root else None
        scope = ReceiptScope(IDENT, FINGERPRINT, test, self.receipts, self.policy.parent, root)
        return check_sensitivity(scope, load_sensitivity(self.policy)[IDENT])[GENERATED]

    def command(self, *extra):
        return [
            "pytest-evidence", "sensitivity", "--root", str(self.root), "--runner", str(self.spec),
            "--policy", str(self.policy), "--decision", "merge", "--evaluation", IDENT,
            "--test", NODE, "--artifact", str(self.artifact), "--output", str(self.receipts), *extra,
        ]  # fmt: skip

    def test_ratio_at_threshold_passes_and_stale_or_tampered_receipts_do_not(self):
        self.prepare()
        _, outcomes = self.produce()
        self.assertEqual(outcomes[GENERATED].outcome, "detected")
        summary_path = self.receipts / IDENT / ".generated.json"
        summary = json.loads(summary_path.read_text())
        self.assertEqual(
            (summary["detected"], summary["total"], summary["kill_ratio"]), (1, 4, 0.25)
        )
        self.assertEqual(", ".join(summary["survivors"]), SURVIVORS)
        mutant_receipts = sorted((self.receipts / IDENT / ".generated").glob("*.json"))
        self.assertEqual(len(mutant_receipts), 4)
        first = json.loads(mutant_receipts[0].read_text())
        self.assertEqual(first["evaluation"], IDENT)
        self.assertIn(first["outcome"], {"detected", "undetected"})
        self.assertEqual(self.status(), "detected")

        self.write_generate(0.26)
        self.assertEqual(
            self.status(), f"generated mutants kill ratio 1/4 is below 0.26; survivors: {SURVIVORS}"
        )
        self.write_generate(0.25, max_mutants=3)
        self.assertEqual(self.status(), "generated mutants are stale, rerun sensitivity --generate")
        self.write_generate(0.25)
        self.assertIn("pass --source-root", self.status(source_root=False))
        self.assertIn("not the gated test", self.status(test="tests/test_other.py::test_other"))
        mutant = next(iter(summary["mutants"]))
        log = self.receipts / IDENT / ".generated" / mutant / "pytest.log"
        original_log = log.read_text()
        log.write_text(original_log + "edited\n")
        self.assertEqual(self.status(), f"mutant {mutant} log does not match its receipt")
        log.write_text(original_log)
        (self.root / "src" / "app.py").write_text(SUBJECT + "# edited\n")
        self.assertEqual(
            self.status(),
            "generated mutants patched file src/app.py changed since the receipt, rerun sensitivity",
        )
        summary_path.unlink()
        self.assertIn("have no receipt", self.status())

    def test_cli_exit_codes_and_refusals(self):
        self.prepare(0.5)
        stdout, stderr = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(stdout), contextlib.redirect_stderr(stderr):
            self.assertEqual(main(self.command("--generate")), 1)
        self.assertIn(
            f"{IDENT}/@generated undetected: kill ratio 1/4 is below 0.5; survivors: {SURVIVORS}",
            stderr.getvalue(),
        )
        self.write_generate(0.25)
        with contextlib.redirect_stdout(stdout), contextlib.redirect_stderr(stderr):
            self.assertEqual(main(self.command("--generate")), 0, stderr.getvalue())
            self.assertEqual(main(self.command()), 2)
        self.assertIn("declares only generated faults", stderr.getvalue())
        self.policy.write_text(
            json.dumps(
                policy_document({IDENT: {"faults": [{"id": "e", "fixture": {"env": {"A": "1"}}}]}})
            )
        )
        with contextlib.redirect_stderr(stderr):
            self.assertEqual(main(self.command("--generate")), 2)
        self.assertIn("declares no generate entry", stderr.getvalue())

    def test_unusable_subjects_are_incomplete(self):
        self.prepare()
        (self.root / "src" / "broken.py").write_text("def (:\n")
        (self.root / "src" / "empty.py").write_text("import os\n")
        cases = {
            "src/broken.py": "src/broken.py is not valid Python at line 1",
            "src/empty.py": "the generate paths yield no mutants",
            "src/missing.py": "src/missing.py is missing from the source checkout",
        }
        for path, message in cases.items():
            self.write_generate(0.25, paths=(path,))
            with self.subTest(path):
                _, outcomes = self.produce()
                self.assertEqual(outcomes[GENERATED].outcome, "incomplete")
                self.assertIn(message, outcomes[GENERATED].detail)
                self.assertNotEqual(self.status(), "detected")


def main(argv):
    from delivery_assurance.main import main as delivery_assurance_main  # noqa: PLC0415

    return delivery_assurance_main(argv)


class GateGenerateTests(GateCase):
    """The gate reports generated mutants under ``@generated`` and blocks on a required gap."""

    def test_missing_receipts_or_checkout_block_the_decision(self):
        generate = {"paths": ["src/app.py"], "min_kill_ratio": 1}
        self.policy.write_text(
            json.dumps(
                {
                    "version": 1,
                    "decisions": {"merge": {"EVAL-001": FINGERPRINT}},
                    "sensitivity": {"EVAL-001": {"generate": generate}},
                }
            )
        )
        verification = {"kind": "test", "test": "tests/test_x.py::test_x"}
        results = [receipt("EVAL-001", "pass", verification=verification)]
        result = self.gate([score("EVAL-001", 1)], results)
        self.assertEqual(result.returncode, 2)
        self.assertIn("EVAL-001 incomplete - sensitivity: no sensitivity receipts", result.stderr)
        flags = ("--sensitivity-receipts", str(self.root / "receipts"))
        result = self.gate([score("EVAL-001", 1)], results, scope_flags=flags)
        self.assertEqual(result.returncode, 2)
        self.assertIn("generated mutants have no source checkout", result.stderr)
        run = max(self.logs.iterdir(), key=lambda path: path.stat().st_mtime_ns)
        summary = json.loads((run / "summary.json").read_text())
        self.assertEqual(list(summary["evaluations"][0]["sensitivity"]), ["@generated"])


if __name__ == "__main__":
    unittest.main()
