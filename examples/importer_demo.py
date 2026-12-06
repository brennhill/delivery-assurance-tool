"""Run an importer rollback evaluation through the real delivery gate."""

import argparse
import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

from delivery_assurance.evidence.test_run.gateways.pytest_worker import toolchain_digest
from delivery_assurance.evidence.test_run.test_run_service import EVIDENCE_DIR, harness_digest
from delivery_assurance.platform.digests import file_digest
from examples.demo import run

ROOT = Path(__file__).resolve().parents[1]
FIXTURES = ROOT / "examples" / "importer"
CRITERION = "importer.SC1"
NODE = "tests/test_importer.py::test_rollback"
ENVIRONMENT = "disposable-importer-demo"


def prepare_workspace(workspace: Path, trudag: str) -> Path:
    docs = workspace / "docs" / "goals"
    docs.mkdir(parents=True)
    (docs / "importer.md").write_text(
        "## Success criteria\n\n- **[importer.SC1]** Rejected rows leave no partial record.\n",
        encoding="utf-8",
    )
    tests = workspace / "tests"
    tests.mkdir()
    shutil.copyfile(FIXTURES / "rollback_check.py", tests / "test_importer.py")
    config = workspace / "pytest.ini"
    config.write_text(
        "[pytest]\nmarkers =\n    criterion(id): assurance criterion\n", encoding="utf-8"
    )
    run(workspace, "git", "init", "-q", "-b", "main")
    run(workspace, trudag, "init")
    return config


def create_artifact(root: Path, *, broken: bool = False) -> Path:
    artifact = root / "importer.py"
    source = (FIXTURES / "app.py").read_text(encoding="utf-8")
    if broken:
        needle = 'database.execute("INSERT INTO rows VALUES (1)")'
        source = source.replace(needle, needle + "\n                database.commit()")
    artifact.write_text(source, encoding="utf-8")
    return artifact


def demo(directory: Path, trudag: str, scenario: str) -> int:
    directory = directory.resolve()
    directory.mkdir()
    workspace = directory / "workspace"
    config = prepare_workspace(workspace, trudag)
    if scenario == "skipped":
        test = workspace / NODE.partition("::")[0]
        test.write_text(
            test.read_text(encoding="utf-8").replace(
                '@pytest.mark.criterion("importer.SC1")',
                '@pytest.mark.skip(reason="unavailable database")\n@pytest.mark.criterion("importer.SC1")',
            ),
            encoding="utf-8",
        )
    cli = [sys.executable, "-m", "delivery_assurance"]
    policy = directory / "policy.json"
    preview = subprocess.check_output(
        [
            *cli,
            "criteria",
            "--root",
            str(workspace),
            "--emit-tsf",
            str(workspace),
            "--from-test",
            CRITERION,
            NODE,
            "--trudag",
            trudag,
        ],
        text=True,
    )
    policy.write_text(preview, encoding="utf-8")
    run(workspace, "git", "add", ".")
    run(
        workspace,
        "git",
        "-c",
        "user.name=Demo",
        "-c",
        "user.email=demo@example.invalid",
        "-c",
        "commit.gpgsign=false",
        "commit",
        "-qm",
        "Approve demo guarantee",
    )

    artifact = create_artifact(directory, broken=scenario == "fail")
    candidate = file_digest(artifact)
    runner = directory / "runner.json"
    runner.write_text(
        json.dumps(
            {
                "python": sys.executable,
                "python_digest": file_digest(Path(sys.executable)),
                "config": str(config),
                "configuration_digest": file_digest(config),
                "pytest_version": pytest.__version__,
                "toolchain_digest": toolchain_digest(),
                "harness_inputs": ["tests"],
                "harness_digest": harness_digest(workspace, ("tests",)),
            }
        ),
        encoding="utf-8",
    )
    evidence = subprocess.check_output(
        [
            *cli,
            "pytest-evidence",
            "--root",
            str(workspace),
            "--runner",
            str(runner),
            "--artifact",
            str(artifact),
            "--candidate",
            candidate,
            "--environment",
            ENVIRONMENT,
            "--criterion",
            CRITERION,
            "--test",
            NODE,
            "--output",
            str(directory / "evidence"),
        ],
        text=True,
    ).strip()
    if scenario == "stale":
        candidate = "sha256:" + "0" * 64
    environment = {**os.environ, EVIDENCE_DIR: evidence}
    return subprocess.run(
        [
            *cli,
            "--workspace",
            str(workspace),
            "--policy",
            str(policy),
            "--decision",
            "merge",
            "--candidate",
            candidate,
            "--environment",
            ENVIRONMENT,
            "--log-dir",
            str(directory / "logs"),
            "--runner-digest",
            file_digest(runner),
            "--trudag",
            trudag,
        ],
        env=environment,
        check=False,
    ).returncode


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("directory", type=Path)
    parser.add_argument("--trudag", default="trudag")
    parser.add_argument("--scenario", choices=("pass", "fail", "skipped", "stale"), default="pass")
    args = parser.parse_args()
    trudag = shutil.which(args.trudag)
    if trudag is None:
        parser.error("trudag is required")
    return demo(args.directory, str(Path(trudag).absolute()), args.scenario)


if __name__ == "__main__":
    sys.exit(main())
