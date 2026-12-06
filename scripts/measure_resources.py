"""Measure gate, systems, criteria, and startup resource use on representative workloads.

Run from a source tree: python scripts/measure_resources.py --source . --trudag "$(which trudag)"
Pass another source tree (for example an exported earlier commit) to compare layouts. The CLI is
invoked as ``from delivery_assurance.main import main`` with the source tree on ``PYTHONPATH``.
"""

import argparse
import json
import os
import shutil
import subprocess
import sys
import tempfile
from dataclasses import asdict, dataclass
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
CANDIDATE = "demo-build-1701"
ENVIRONMENT = "demo-runner-image-v1"
SYSTEMS = ("billing", "checkout", "reports", "media")
CRITERIA_DOCS = 200
CRITERIA_TESTS = 2000


@dataclass(frozen=True)
class Measurement:
    workload: str
    exit_code: int
    elapsed_seconds: float
    child_cpu_seconds: float
    peak_child_rss_mib: float
    subprocesses: int
    log_bytes: int


def rss_mib(value: int) -> float:
    # macOS reports bytes, Linux reports KiB.
    return value / (1024 * 1024) if sys.platform == "darwin" else value / 1024


def counting_shim(directory: Path, name: str, target: str, counter: Path) -> Path:
    shim = directory / name
    shim.write_text(f'#!/bin/sh\necho {name} >> "{counter}"\nexec "{target}" "$@"\n')
    shim.chmod(0o700)
    return shim


def run(command: list[str], cwd: Path, env: dict[str, str] | None = None) -> None:
    subprocess.run(command, cwd=cwd, env=env, check=True, capture_output=True)


def tree_bytes(path: Path) -> int:
    return sum(item.stat().st_size for item in path.rglob("*") if item.is_file())


_PROBE = """
import json, resource, subprocess, sys, time
start = time.perf_counter()
status = subprocess.run(sys.argv[1:], check=False, capture_output=True).returncode
elapsed = time.perf_counter() - start
usage = resource.getrusage(resource.RUSAGE_CHILDREN)
print(json.dumps([status, elapsed, usage.ru_utime + usage.ru_stime, usage.ru_maxrss]))
"""


def measure(  # noqa: PLR0913, PLR0917
    name: str, command: list[str], cwd: Path, env: dict[str, str], counter: Path, logs: Path | None
) -> Measurement:
    """Run the command under a fresh probe so peak RSS covers only this workload."""
    counter.write_text("")
    if logs is not None:
        shutil.rmtree(logs, ignore_errors=True)
    probe = subprocess.run(
        [sys.executable, "-c", _PROBE, *command],
        cwd=cwd,
        env=env,
        check=True,
        capture_output=True,
        text=True,
    )
    status, elapsed, cpu, peak = json.loads(probe.stdout)
    spawned = len(counter.read_text().split())
    return Measurement(
        name,
        status,
        round(elapsed, 3),
        round(cpu, 3),
        round(rss_mib(peak), 1),
        spawned,
        tree_bytes(logs) if logs is not None and logs.exists() else 0,
    )


def demo_workspace(source: Path, workspace: Path, trudag: str, candidate: str = CANDIDATE) -> str:
    sys.path.insert(0, str(source / "examples"))
    try:
        import demo  # type: ignore[import-not-found]  # noqa: PLC0415 — the demo module belongs to the measured source tree.
    finally:
        sys.path.pop(0)
    demo.setup(workspace, trudag)
    fingerprint: str = demo.fingerprint(workspace)
    demo.write_receipt(workspace, "pass", fingerprint)
    receipt_path = workspace / "verified-receipt.json"
    receipt = json.loads(receipt_path.read_text())
    receipt_path.write_text(json.dumps({**receipt, "candidate": candidate}) + "\n")
    return fingerprint


def criteria_repo(root: Path) -> None:
    (root / "docs" / "goals").mkdir(parents=True)
    (root / "tests").mkdir()
    for doc in range(CRITERIA_DOCS):
        items = "\n".join(f"- **[goal{doc}.SC{n}]** Behaviour {n} holds." for n in range(1, 6))
        (root / "docs" / "goals" / f"goal{doc}.md").write_text(
            f"# Goal {doc}\n\n## Success criteria\n\n{items}\n"
        )
    for test in range(CRITERIA_TESTS):
        doc, number = test % CRITERIA_DOCS, test % 5 + 1
        (root / "tests" / f"test_{test}.py").write_text(
            f'import pytest\n\n\n@pytest.mark.criterion("goal{doc}.SC{number}")\n'
            f"def test_case_{test}():\n    assert True\n"
        )


def main() -> int:  # noqa: PLR0915
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source", type=Path, default=ROOT, help="source tree to measure")
    parser.add_argument("--trudag", required=True, help="absolute TruDAG executable")
    parser.add_argument("--repeat", type=int, default=3)
    parser.add_argument("--output", type=Path, help="write JSON results here")
    args = parser.parse_args()
    source = args.source.resolve()
    git = shutil.which("git")
    if git is None:
        parser.error("git is required")
    with tempfile.TemporaryDirectory() as temporary:
        work = Path(temporary)
        shims = work / "shims"
        shims.mkdir()
        counter = work / "spawned.txt"
        counting_shim(shims, "git", git, counter)
        trudag = counting_shim(shims, "trudag", args.trudag, counter)
        env = {
            **os.environ,
            "PYTHONPATH": str(source),
            "PATH": f"{shims}{os.pathsep}{os.environ['PATH']}",
        }
        cli = [
            sys.executable,
            "-c",
            "import sys; from delivery_assurance.main import main; sys.exit(main())",
        ]

        gate_ws = work / "gate"
        fingerprint = demo_workspace(source, gate_ws, args.trudag)
        policy = work / "policy.json"
        policy.write_text(
            json.dumps({"version": 1, "decisions": {"merge": {"EVAL-001": fingerprint}}})
        )

        app = work / "app"
        (app / "src" / "billing").mkdir(parents=True)
        (app / "src" / "billing" / "a.txt").write_text("a\n")
        identity = [
            "-c",
            "user.name=M",
            "-c",
            "user.email=m@example.invalid",
            "-c",
            "commit.gpgsign=false",
        ]
        run([git, "init", "-q"], app)
        run([git, "add", "-A"], app)
        run([git, *identity, "commit", "-qm", "base"], app)
        base = subprocess.run(
            [git, "rev-parse", "HEAD"], cwd=app, check=True, capture_output=True, text=True
        ).stdout.strip()
        (app / "src" / "billing" / "a.txt").write_text("b\n")
        run([git, *identity, "commit", "-qam", "change"], app)
        head = subprocess.run(
            [git, "rev-parse", "HEAD"], cwd=app, check=True, capture_output=True, text=True
        ).stdout.strip()

        systems: dict[str, object] = {}
        plan = {"version": 1, "global_paths": ["shared"], "systems": systems}
        dependencies = {
            "billing": [],
            "checkout": ["billing"],
            "reports": ["checkout"],
            "media": [],
        }
        for name in SYSTEMS:
            workspace = work / "graphs" / name
            digest = demo_workspace(source, workspace, args.trudag, head)
            (workspace.parent / f"{name}.json").write_text(
                json.dumps({"version": 1, "decisions": {"merge": {"EVAL-001": digest}}})
            )
            systems[name] = {
                "workspace": f"graphs/{name}",
                "policy": f"graphs/{name}.json",
                "decision": "merge",
                "paths": [f"src/{name}"],
                "depends_on": dependencies[name],
            }
        plan_path = work / "plan.json"
        plan_path.write_text(json.dumps(plan))

        criteria_root = work / "criteria"
        criteria_repo(criteria_root)

        logs = work / "logs"
        tail = ["--environment", ENVIRONMENT, "--log-dir", str(logs), "--trudag", str(trudag)]
        common = ["--candidate", CANDIDATE, *tail]
        workloads = {
            "startup-help": ([*cli, "--help"], None),
            "gate-pass": (
                [
                    *cli,
                    "--workspace",
                    str(gate_ws),
                    "--policy",
                    str(policy),
                    "--decision",
                    "merge",
                    *common,
                ],
                logs,
            ),
            "systems-all": (
                [*cli, "systems", "--plan", str(plan_path), "--all", "--candidate", head, *tail],
                logs,
            ),
            "systems-affected": (
                [
                    *cli,
                    "systems",
                    "--plan",
                    str(plan_path),
                    "--repo",
                    str(app),
                    "--base",
                    base,
                    "--candidate",
                    head,
                    *tail,
                ],
                logs,
            ),
            "criteria-scan": ([*cli, "criteria", "--root", str(criteria_root), "--no-lock"], None),
        }
        results = []
        for name, (command, log_dir) in workloads.items():
            runs = [measure(name, command, work, env, counter, log_dir) for _ in range(args.repeat)]
            ordered = sorted(runs, key=lambda item: item.elapsed_seconds)
            results.append(ordered[len(ordered) // 2])
    rows = [asdict(item) for item in results]
    report = {
        "source": str(source),
        "python": sys.version.split()[0],
        "platform": sys.platform,
        "cpus": os.cpu_count(),
        "repeat": args.repeat,
        "results": rows,
    }
    text = json.dumps(report, indent=2)
    if args.output:
        args.output.write_text(text + "\n")
    print(text)
    return 0 if all(row["exit_code"] in (0, 1) for row in rows) else 1


if __name__ == "__main__":
    sys.exit(main())
