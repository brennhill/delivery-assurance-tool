"""Each run leaves a reviewer summary of what the decision rested on, without terminal noise."""

import json
import unittest

from delivery_assurance.gating.summary.summary_service import render_markdown
from tests.gating.gate.test_gate import GateCase, receipt, score
from tests.gating.system.test_systems import SystemsCase


class GateSummaryTests(GateCase):
    def run_summary(self):
        (run,) = self.logs.iterdir()
        return json.loads((run / "summary.json").read_text()), (run / "summary.md").read_text()

    def test_pass_lists_every_evaluation_and_its_evidence(self):
        result = self.gate(
            [score("EVAL-001", 1), score("EVAL-002", 1)],
            [receipt("EVAL-001", "pass"), receipt("EVAL-002", "pass")],
        )
        self.assertEqual((result.returncode, result.stderr), (0, ""))
        summary, markdown = self.run_summary()
        self.assertEqual(summary["result"], "pass")
        self.assertEqual([e["id"] for e in summary["evaluations"]], ["EVAL-001", "EVAL-002"])
        self.assertTrue(all(e["evidence"] for e in summary["evaluations"]))
        self.assertIn("# Delivery assurance: merge — PASS", markdown)
        self.assertIn("| EVAL-001 | pass |", markdown)

    def test_contradiction_and_decision_errors(self):
        self.gate(
            [score("EVAL-001", 0), score("EVAL-002", 1)],
            [receipt("EVAL-001", "fail"), receipt("EVAL-002", "pass")],
        )
        summary, _ = self.run_summary()
        self.assertEqual(summary["result"], "contradiction")
        self.assertEqual(summary["evaluations"][0]["result"], "contradiction")
        for run in self.logs.iterdir():
            for item in run.iterdir():
                item.unlink()
            run.rmdir()
        self.gate(lint_exit=3)
        summary, markdown = self.run_summary()
        self.assertEqual(summary["result"], "incomplete")
        self.assertIn("trudag manage lint exited 3", summary["decision_errors"][0])
        self.assertIn("Decision incomplete:", markdown)


class SystemsSummaryTests(SystemsCase):
    def test_systems_summary_combines_selection_systems_and_coverage(self):
        self.change("src/billing/settle.py")
        result = self.run_gate(
            "--repo", str(self.repo), "--base", self.base, outcomes={"checkout": "fail"}
        )
        self.assertEqual(result.returncode, 1)
        (run,) = self.logs.iterdir()
        summary = json.loads((run / "summary.json").read_text())
        self.assertEqual(summary["result"], "contradiction")
        self.assertEqual(sorted(summary["systems"]), ["billing", "checkout", "reports"])
        self.assertEqual(summary["systems"]["checkout"]["result"], "contradiction")
        self.assertEqual(summary["coverage"]["unassessed"], ["billing"])
        markdown = (run / "summary.md").read_text()
        self.assertIn("## checkout — CONTRADICTION", markdown)
        self.assertIn("billing: no inputs manifest", markdown)


class RenderTests(unittest.TestCase):
    def test_cells_are_escaped(self):
        markdown = render_markdown(
            {
                "decision": "merge",
                "result": "incomplete",
                "candidate": "c",
                "environment": "e",
                "evaluations": [
                    {"id": "E|1", "result": "incomplete", "evidence": None, "message": "a\nb"}
                ],
            }
        )
        self.assertIn("| E\\|1 | incomplete |  | a b |", markdown)
        self.assertIn(
            "No required evaluation",
            render_markdown(
                {
                    "decision": "d",
                    "result": "pass",
                    "candidate": "c",
                    "environment": "e",
                    "evaluations": [],
                }
            ),
        )


if __name__ == "__main__":
    unittest.main()
