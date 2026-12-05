"""Weakening a policy needs a recorded approval; strengthening and digest refreshes do not."""

import contextlib
import copy
import io
import json
import subprocess
import tempfile
import unittest
from decimal import Decimal
from pathlib import Path

from delivery_assurance.gating.policy_change.policy_change_cli import policy_change_cli_main as main
from delivery_assurance.gating.policy_change.policy_change_service import ChangeKind, diff_policies
from delivery_assurance.platform.documents import GateError

A, B = "sha256:" + "a" * 64, "sha256:" + "b" * 64
OBLIGATION = {
    "property": "lease@1",
    "assumptions": ["clock-monotonic"],
    "subject": "lease-impl@1",
    "verifier": "tlc@2",
    "configuration": A,
    "evaluation": A,
    "verification": {"kind": "bounded-model", "bounds": {"workers": 3}},
}
APPROVAL = {"approver": "Owner", "date": "2026-12-05", "record": "https://example.invalid/r/1"}


def v2(**entries):
    return {"version": 2, "decisions": {"merge": entries}}


class ClassificationTests(unittest.TestCase):
    def changes(self, before, after):
        diff = diff_policies(before, after, Path())
        return {(item.kind, item.change) for item in diff.changes}, diff.unapproved

    def test_v1_add_remove_and_refresh(self):
        before = {"version": 1, "decisions": {"merge": {"E1": A, "E2": A}, "deploy": {"E1": A}}}
        after = {"version": 1, "decisions": {"merge": {"E1": B, "E3": A}, "promote": {"E1": A}}}
        changes, unapproved = self.changes(before, after)
        self.assertEqual(
            changes,
            {
                (ChangeKind.REFRESH, "refresh merge/E1"),
                (ChangeKind.WEAKENING, "remove merge/E2"),
                (ChangeKind.STRENGTHENING, "add merge/E3"),
                (ChangeKind.WEAKENING, "remove decision deploy"),
                (ChangeKind.STRENGTHENING, "add decision promote"),
            },
        )
        self.assertEqual(unapproved, ["remove decision deploy", "remove merge/E2"])

    def test_v2_obligation_changes(self):
        after = copy.deepcopy(OBLIGATION)
        after.update(evaluation=B, verifier="tlc@1", assumptions=["clock-monotonic", "fair"])
        after["verification"]["bounds"] = {"workers": 2, "leases": 4}
        changes, _ = self.changes(v2(O=OBLIGATION), v2(O=after))
        self.assertEqual(
            changes,
            {
                (ChangeKind.REFRESH, "refresh merge/O"),
                (ChangeKind.WEAKENING, "change merge/O verifier"),
                (ChangeKind.WEAKENING, "accept merge/O assumption fair"),
                (ChangeKind.WEAKENING, "narrow merge/O bound workers"),
                (ChangeKind.STRENGTHENING, "widen merge/O bound leases"),
            },
        )

    def test_proof_scope_and_verification_presence(self):
        proof = {
            **OBLIGATION,
            "verification": {
                "kind": "implementation-proof",
                "obligations": ["safe", "live"],
                "assumptions": [],
            },
        }
        after = copy.deepcopy(proof)
        after["verification"] = {
            "kind": "implementation-proof",
            "obligations": ["safe"],
            "assumptions": ["axiom"],
        }
        changes, _ = self.changes(v2(O=proof), v2(O=after))
        self.assertIn((ChangeKind.WEAKENING, "drop merge/O proof obligation live"), changes)
        self.assertIn((ChangeKind.WEAKENING, "accept merge/O proof assumption axiom"), changes)
        bare = {k: v for k, v in OBLIGATION.items() if k != "verification"}
        self.assertIn(
            (ChangeKind.WEAKENING, "remove merge/O verification"),
            self.changes(v2(O=OBLIGATION), v2(O=bare))[0],
        )
        self.assertIn(
            (ChangeKind.STRENGTHENING, "add merge/O verification"),
            self.changes(v2(O=bare), v2(O=OBLIGATION))[0],
        )
        kinds = {**OBLIGATION, "verification": {"kind": "test", "test": "t"}}
        self.assertIn(
            (ChangeKind.WEAKENING, "change merge/O verification kind"),
            self.changes(v2(O=OBLIGATION), v2(O=kinds))[0],
        )

    def test_unrecognized_changes_are_weakening(self):
        before = {"version": 1, "metadata": 1, "decisions": {"merge": {"E": A}}}
        changes, _ = self.changes(before, {**before, "metadata": 2})
        self.assertEqual(changes, {(ChangeKind.WEAKENING, "change policy metadata")})
        changes, _ = self.changes(before, {**before, "version": 2})
        self.assertEqual(changes, {(ChangeKind.WEAKENING, "change policy version")})
        odd = {**OBLIGATION, "note": "x"}
        self.assertIn(
            (ChangeKind.WEAKENING, "change merge/O note"),
            self.changes(v2(O=OBLIGATION), v2(O=odd))[0],
        )

    def test_sensitivity_levels_and_faults(self):
        fault = {"id": "f1", "patch": "faults/f1.patch"}
        before = {
            "version": 1,
            "decisions": {"merge": {"E": A}},
            "sensitivity": {"E": {"level": "required", "faults": [fault]}},
        }
        after = {**before, "sensitivity": {"E": {"level": "advisory", "faults": []}}}
        changes, _ = self.changes(before, after)
        self.assertEqual(
            changes,
            {
                (ChangeKind.WEAKENING, "lower sensitivity E"),
                (ChangeKind.WEAKENING, "remove fault E/f1"),
            },
        )
        changes, _ = self.changes(after, before)
        self.assertEqual(
            changes,
            {
                (ChangeKind.STRENGTHENING, "raise sensitivity E"),
                (ChangeKind.STRENGTHENING, "add fault E/f1"),
            },
        )
        edited = {
            **before,
            "sensitivity": {"E": {"level": "required", "faults": [{**fault, "patch": "x"}]}},
        }
        self.assertIn((ChangeKind.WEAKENING, "change faults E"), self.changes(before, edited)[0])
        implicit = {**before, "sensitivity": {"E": {"faults": [fault]}}}
        self.assertEqual(self.changes(before, implicit)[0], set())
        self.assertEqual(
            self.changes(implicit, after)[0],
            {
                (ChangeKind.WEAKENING, "lower sensitivity E"),
                (ChangeKind.WEAKENING, "remove fault E/f1"),
            },
        )

    def test_generate_entries(self):
        """Loosening generated mutants (dat-prd.6) is weakening; tightening is strengthening."""
        base = {"version": 1, "decisions": {"merge": {"E": A}}}
        generate = {"paths": ["src/a.py", "src/b.py"], "min_kill_ratio": Decimal("0.8")}
        before = {**base, "sensitivity": {"E": {"generate": generate}}}

        def edited(**changes):
            return {**base, "sensitivity": {"E": {"generate": {**generate, **changes}}}}

        looser = edited(paths=["src/a.py"], min_kill_ratio=Decimal("0.75"), max_mutants=49)
        self.assertEqual(
            self.changes(before, looser)[0],
            {
                (ChangeKind.WEAKENING, "remove generate path E/src/b.py"),
                (ChangeKind.WEAKENING, "lower min_kill_ratio E"),
                (ChangeKind.WEAKENING, "lower max_mutants E"),
            },
        )
        self.assertEqual(
            self.changes(looser, before)[0],
            {
                (ChangeKind.STRENGTHENING, "add generate path E/src/b.py"),
                (ChangeKind.STRENGTHENING, "raise min_kill_ratio E"),
                (ChangeKind.STRENGTHENING, "raise max_mutants E"),
            },
        )
        self.assertEqual(self.changes(before, edited(max_mutants=50))[0], set())
        removed = {**base, "sensitivity": {"E": {"faults": [{"id": "f", "patch": "p"}]}}}
        self.assertIn((ChangeKind.WEAKENING, "remove generate E"), self.changes(before, removed)[0])
        self.assertIn(
            (ChangeKind.STRENGTHENING, "add generate E"), self.changes(removed, before)[0]
        )
        odd = edited(min_kill_ratio="high")
        self.assertEqual(
            self.changes(before, odd)[0], {(ChangeKind.WEAKENING, "change generate E")}
        )
        self.assertIn(
            (ChangeKind.WEAKENING, "lower min_kill_ratio E"),
            self.changes(before, edited(min_kill_ratio=Decimal("0.79")))[0],
        )

    def test_signing_requirement(self):
        base = {"version": 1, "decisions": {"merge": {"E": A}}}
        signed = {**base, "signing": {"identity": "ci", "issuer": "https://issuer.invalid"}}
        other = {**base, "signing": {"identity": "dev", "issuer": "https://issuer.invalid"}}
        self.assertEqual(
            self.changes(base, signed)[0], {(ChangeKind.STRENGTHENING, "require signing")}
        )
        self.assertEqual(
            self.changes(signed, base)[0], {(ChangeKind.WEAKENING, "stop requiring signing")}
        )
        self.assertEqual(
            self.changes(signed, other)[0], {(ChangeKind.WEAKENING, "change signing identity")}
        )

    def test_version_change_still_diffs_decisions(self):
        before = {"version": 1, "decisions": {"merge": {"A": A, "B": A}}}
        after = {"version": 2, "decisions": {"merge": {"A": OBLIGATION}}}
        changes, unapproved = self.changes(before, after)
        self.assertEqual(
            changes,
            {
                (ChangeKind.WEAKENING, "change policy version"),
                (ChangeKind.WEAKENING, "change merge/A"),
                (ChangeKind.WEAKENING, "remove merge/B"),
            },
        )
        self.assertIn("remove merge/B", unapproved)

    def test_approvals_present_at_the_baseline_do_not_count_again(self):
        approval = {"change": "remove merge/B", **APPROVAL}
        before = {"version": 1, "decisions": {"merge": {"A": A}}, "approvals": [approval]}
        after = {"version": 1, "decisions": {"merge": {}}, "approvals": [approval]}
        after["decisions"]["merge"] = {}
        before["decisions"]["merge"]["B"] = A
        diff = diff_policies(before, after, Path())
        self.assertIn("remove merge/B", diff.unapproved)
        fresh = {**approval, "date": "2026-12-06"}
        diff = diff_policies(before, {**after, "approvals": [approval, fresh]}, Path())
        self.assertNotIn("remove merge/B", diff.unapproved)

    def companion(self, kind, before, after):
        policy = {"version": 1, "decisions": {"merge": {"E": A}}}
        diff = diff_policies(policy, policy, Path(), {kind: (before, after)})
        return {(item.kind, item.change) for item in diff.changes}

    def test_inputs_manifest_narrowing_is_weakening(self):
        before = {
            "version": 1,
            "evaluations": {
                "E": {"fingerprint": ["checks", "fixtures"]},
                "F": {"fingerprint": ["f"]},
            },
        }
        after = {"version": 1, "root": "..", "evaluations": {"E": {"fingerprint": ["checks", "x"]}}}
        self.assertEqual(
            self.companion("inputs", before, after),
            {
                (ChangeKind.WEAKENING, "change inputs root"),
                (ChangeKind.WEAKENING, "undeclare inputs F"),
                (ChangeKind.WEAKENING, "drop inputs E/fingerprint fixtures"),
                (ChangeKind.STRENGTHENING, "add inputs E/fingerprint x"),
            },
        )
        self.assertEqual(self.companion("inputs", {}, after), set())

    def test_plan_loosening_is_weakening(self):
        system = {
            "workspace": "w",
            "policy": "p",
            "decision": "merge",
            "paths": ["src/a", "src/b"],
            "depends_on": ["b"],
        }
        before = {
            "version": 1,
            "require_coverage": True,
            "global_paths": ["assurance"],
            "systems": {"a": system, "b": {**system, "depends_on": []}},
        }
        after = {
            "version": 1,
            "global_paths": [],
            "systems": {
                "a": {
                    **system,
                    "paths": ["src/a"],
                    "depends_on": [],
                    "decision": "x",
                    "inputs": "i.json",
                }
            },
        }
        self.assertEqual(
            self.companion("plan", before, after),
            {
                (ChangeKind.WEAKENING, "stop requiring plan coverage"),
                (ChangeKind.WEAKENING, "drop plan global path assurance"),
                (ChangeKind.WEAKENING, "remove system b"),
                (ChangeKind.WEAKENING, "unmap a path src/b"),
                (ChangeKind.WEAKENING, "drop a dependency b"),
                (ChangeKind.WEAKENING, "change system a decision"),
                (ChangeKind.STRENGTHENING, "change system a inputs"),
            },
        )

    def test_runner_harness_narrowing_is_weakening(self):
        before = {
            "harness_inputs": ["tests", "conftest.py"],
            "harness_digest": A,
            "pytest_version": "9",
        }
        after = {"harness_inputs": ["tests"], "harness_digest": B, "pytest_version": "8"}
        self.assertEqual(
            self.companion("runner", before, after),
            {
                (ChangeKind.WEAKENING, "drop runner harness input conftest.py"),
                (ChangeKind.REFRESH, "refresh runner harness_digest"),
                (ChangeKind.WEAKENING, "change runner pytest_version"),
            },
        )
        with self.assertRaisesRegex(GateError, "must be JSON objects"):
            self.companion("runner", [], after)

    def test_new_policy_is_all_strengthening(self):
        changes, unapproved = self.changes({}, {"version": 1, "decisions": {"merge": {"E": A}}})
        self.assertEqual(changes, {(ChangeKind.STRENGTHENING, "add decision merge")})
        self.assertEqual(unapproved, [])


class CliTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.policy = self.root / "policy.json"
        self.lock = self.root / "policy.lock.json"

    def write_policy(self, data):
        self.policy.write_text(json.dumps(data))

    def run_tool(self, *args):
        stderr = io.StringIO()
        with contextlib.redirect_stderr(stderr):
            status = main(["--policy", str(self.policy), *args])
        return status, stderr.getvalue()

    def test_lock_workflow_requires_approval_for_weakening(self):
        policy = {"version": 1, "decisions": {"merge": {"E1": A, "E2": A}}}
        self.write_policy(policy)
        self.assertEqual(self.run_tool("--lock", str(self.lock), "--write-lock")[0], 0)
        self.write_policy({"version": 1, "decisions": {"merge": {"E1": B}}})
        status, stderr = self.run_tool("--lock", str(self.lock), "--write-lock")
        self.assertEqual(status, 1)
        self.assertIn(
            'weakening remove merge/E2 - needs approval: add {"change": "remove merge/E2"', stderr
        )
        self.assertEqual(json.loads(self.lock.read_text())["policy"], policy)
        approved = {
            "version": 1,
            "decisions": {"merge": {"E1": B}},
            "approvals": [{"change": "remove merge/E2", **APPROVAL}],
        }
        self.write_policy(approved)
        status, stderr = self.run_tool("--lock", str(self.lock), "--write-lock")
        self.assertEqual(status, 0, stderr)
        self.assertIn("weakening remove merge/E2 - approved", stderr)
        self.assertEqual(self.run_tool("--lock", str(self.lock)), (0, ""))

    def test_lock_covers_companion_files(self):
        policy = {"version": 1, "decisions": {"merge": {"E": A}}}
        inputs = self.root / "policy.inputs.json"
        self.write_policy(policy)
        inputs.write_text(
            json.dumps({"version": 1, "evaluations": {"E": {"fingerprint": ["a", "b"]}}})
        )
        lock = ("--lock", str(self.lock))
        self.assertEqual(self.run_tool(*lock, "--inputs", str(inputs), "--write-lock")[0], 0)
        self.assertEqual(self.run_tool(*lock, "--write-lock")[0], 0)
        self.assertIn("inputs", json.loads(self.lock.read_text()))
        inputs.write_text(json.dumps({"version": 1, "evaluations": {"E": {"fingerprint": ["a"]}}}))
        status, stderr = self.run_tool(*lock, "--inputs", str(inputs))
        self.assertEqual(status, 1)
        self.assertIn("weakening drop inputs E/fingerprint b - needs approval", stderr)

    def test_invalid_approvals_fail(self):
        self.write_policy(
            {
                "version": 1,
                "decisions": {"merge": {"E": A}},
                "approvals": [
                    {"change": "x", **APPROVAL, "record": "missing.md"},
                    {"change": "y", "approver": "", "date": "2026-13-01", "record": "r"},
                ],
            }
        )
        status, stderr = self.run_tool("--lock", str(self.lock))
        self.assertEqual(status, 1)
        self.assertIn("approval 0 record missing.md not found", stderr)
        self.assertIn("approval 1 needs change", stderr)
        (self.root / "missing.md").write_text("decision\n")
        self.write_policy(
            {
                "version": 1,
                "decisions": {"merge": {"E": A}},
                "approvals": [{"change": "x", **APPROVAL, "record": "missing.md"}],
            }
        )
        self.assertEqual(self.run_tool("--lock", str(self.lock))[0], 0)

    def test_compares_against_the_base_commit(self):
        git = [
            "git",
            "-c",
            "user.name=T",
            "-c",
            "user.email=t@example.invalid",
            "-c",
            "commit.gpgsign=false",
        ]
        subprocess.run(["git", "init", "-q"], cwd=self.root, check=True)
        (self.root / "README").write_text("x\n")
        subprocess.run([*git, "add", "-A"], cwd=self.root, check=True)
        subprocess.run([*git, "commit", "-qm", "empty"], cwd=self.root, check=True)
        first = subprocess.run(
            ["git", "rev-parse", "HEAD"], cwd=self.root, check=True, capture_output=True, text=True
        ).stdout.strip()
        self.write_policy({"version": 1, "decisions": {"merge": {"E1": A, "E2": A}}})
        self.assertEqual(self.run_tool("--repo", str(self.root), "--base", first)[0], 0)
        subprocess.run([*git, "add", "-A"], cwd=self.root, check=True)
        subprocess.run([*git, "commit", "-qm", "policy"], cwd=self.root, check=True)
        base = subprocess.run(
            ["git", "rev-parse", "HEAD"], cwd=self.root, check=True, capture_output=True, text=True
        ).stdout.strip()
        self.write_policy({"version": 1, "decisions": {"merge": {"E1": A}}})
        status, stderr = self.run_tool("--repo", str(self.root), "--base", base)
        self.assertEqual(status, 1)
        self.assertIn("remove merge/E2", stderr)

    def test_usage_errors(self):
        self.write_policy({"version": 1, "decisions": {}})
        self.assertEqual(self.run_tool("--base", "abc")[0], 2)
        self.lock.write_text("[]")
        self.assertIn("policy lock must be", self.run_tool("--lock", str(self.lock))[1])
        outside = tempfile.TemporaryDirectory()
        self.addCleanup(outside.cleanup)
        status, stderr = self.run_tool("--repo", outside.name, "--base", "abc")
        self.assertEqual(status, 2)
        self.assertIn("is not inside", stderr)


if __name__ == "__main__":
    unittest.main()
