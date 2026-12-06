"""Policy fingerprints follow declared inputs, so an edited check cannot reuse stale evidence."""

import contextlib
import io
import json
import tempfile
import unittest
from pathlib import Path

from delivery_assurance.evidence.fingerprint.fingerprint_cli import fingerprint_cli_main as main
from delivery_assurance.gating.policy.policy_domain import obligation_fingerprint
from delivery_assurance.platform.digests import input_digest

STALE = "sha256:" + "0" * 64
OBLIGATION = {
    "property": "lease-exclusive@1",
    "assumptions": [],
    "subject": "lease@1",
    "verifier": "model-checker@3",
    "configuration": STALE,
    "evaluation": STALE,
}


class FingerprintTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        (self.root / "checks").mkdir()
        (self.root / "checks" / "readiness.py").write_text("assert ready\n")
        (self.root / "checks" / "fixture.json").write_text("{}\n")
        (self.root / "model.cfg").write_text("bound = 3\n")
        self.policy = self.root / "policy.json"
        self.inputs = self.root / "policy.inputs.json"

    def write(self, path, data):
        path.write_text(json.dumps(data))

    def run_tool(self, *extra):
        stderr = io.StringIO()
        with contextlib.redirect_stderr(stderr):
            status = main(["--policy", str(self.policy), "--inputs", str(self.inputs), *extra])
        return status, stderr.getvalue()

    def test_v1_detects_refreshes_and_tracks_input_edits(self):
        self.write(
            self.policy,
            {
                "version": 1,
                "metadata": 0.5,
                "decisions": {"merge": {"EVAL-1": STALE, "MANUAL": STALE}},
            },
        )
        self.write(
            self.inputs, {"version": 1, "evaluations": {"EVAL-1": {"fingerprint": ["checks"]}}}
        )
        status, stderr = self.run_tool()
        self.assertEqual(status, 1)
        self.assertIn("merge/EVAL-1 stale - fingerprint", stderr)
        self.assertIn("merge/MANUAL note - no declared inputs", stderr)
        self.assertEqual(self.run_tool("--write")[0], 0)
        written = self.policy.read_text()
        self.assertIn('"metadata": 0.5', written)
        self.assertEqual(
            json.loads(written)["decisions"]["merge"]["EVAL-1"],
            input_digest(self.root, ("checks",)),
        )
        self.assertEqual(
            self.run_tool(),
            (0, "merge/MANUAL note - no declared inputs; its fingerprint is maintained by hand\n"),
        )
        (self.root / "checks" / "fixture.json").write_text('{"changed": true}\n')
        self.assertEqual(self.run_tool()[0], 1)

    def test_v2_refreshes_obligation_digests_and_its_fingerprint(self):
        self.write(self.policy, {"version": 2, "decisions": {"merge": {"OBL-1": OBLIGATION}}})
        self.write(
            self.inputs,
            {
                "version": 1,
                "evaluations": {
                    "OBL-1": {"evaluation": ["checks/readiness.py"], "configuration": ["model.cfg"]}
                },
            },
        )
        before = obligation_fingerprint("OBL-1", OBLIGATION)
        status, stderr = self.run_tool("--write")
        self.assertEqual(status, 0, stderr)
        self.assertEqual(stderr.count("refreshed"), 2)
        obligation = json.loads(self.policy.read_text())["decisions"]["merge"]["OBL-1"]
        self.assertEqual(obligation["configuration"], input_digest(self.root, ("model.cfg",)))
        self.assertNotEqual(obligation_fingerprint("OBL-1", obligation), before)

    def test_manifest_root_is_relative_to_the_manifest(self):
        nested = self.root / "assurance"
        nested.mkdir()
        self.inputs = nested / "inputs.json"
        self.write(
            self.inputs,
            {"version": 1, "root": "..", "evaluations": {"E": {"fingerprint": ["model.cfg"]}}},
        )
        self.write(
            self.policy,
            {"version": 1, "decisions": {"merge": {"E": input_digest(self.root, ("model.cfg",))}}},
        )
        self.assertEqual(self.run_tool(), (0, ""))

    def test_generated_criteria_evaluations_are_left_to_the_generator(self):
        self.write(self.policy, {"version": 1, "decisions": {"merge": {"CRITEVAL-A_SC1": STALE}}})
        self.write(
            self.inputs,
            {"version": 1, "evaluations": {"CRITEVAL-A_SC1": {"fingerprint": ["checks"]}}},
        )
        status, stderr = self.run_tool("--write")
        self.assertEqual(status, 0)
        self.assertIn("merge/CRITEVAL-A_SC1 note - generated from a criterion", stderr)
        self.assertEqual(
            json.loads(self.policy.read_text())["decisions"]["merge"]["CRITEVAL-A_SC1"], STALE
        )

    def test_unused_declarations_fail(self):
        self.write(self.policy, {"version": 1, "decisions": {"merge": {"E": STALE}}})
        self.write(
            self.inputs,
            {
                "version": 1,
                "evaluations": {
                    "E": {"fingerprint": ["model.cfg"]},
                    "OLD": {"fingerprint": ["model.cfg"]},
                },
            },
        )
        status, stderr = self.run_tool("--write")
        self.assertEqual(status, 1)
        self.assertIn("OLD unused", stderr)

    def test_invalid_inputs_are_incomplete(self):
        self.write(self.policy, {"version": 1, "decisions": {"merge": {"E": STALE}}})
        cases = {
            "not valid for a version 1": {
                "version": 1,
                "evaluations": {"E": {"evaluation": ["model.cfg"]}},
            },
            "nonempty path lists": {"version": 1, "evaluations": {"E": {"fingerprint": []}}},
            "requires version 1": {"version": 2, "evaluations": {}},
            "invalid input": {"version": 1, "evaluations": {"E": {"fingerprint": ["../outside"]}}},
        }
        for message, manifest in cases.items():
            with self.subTest(message):
                self.write(self.inputs, manifest)
                status, stderr = self.run_tool()
                self.assertEqual(status, 2)
                self.assertIn(message, stderr)
        self.write(
            self.inputs, {"version": 1, "evaluations": {"E": {"fingerprint": ["model.cfg"]}}}
        )
        self.write(self.policy, {"version": 3, "decisions": {}})
        self.assertEqual(self.run_tool()[0], 2)
        self.write(self.policy, {"version": 2, "decisions": {"merge": {"E": STALE}}})
        self.write(self.inputs, {"version": 1, "evaluations": {"E": {"evaluation": ["model.cfg"]}}})
        self.assertIn("verification obligation", self.run_tool()[1])


if __name__ == "__main__":
    unittest.main()
