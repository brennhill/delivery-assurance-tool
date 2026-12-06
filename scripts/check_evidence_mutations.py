"""Run focused evidence guard mutations in temporary source copies."""

import shutil
import subprocess
import sys
import tempfile
from dataclasses import dataclass
from pathlib import Path


@dataclass(frozen=True)
class Mutation:
    module: str
    original: str
    replacement: str


MUTATIONS = (
    Mutation(
        "delivery_assurance/gating/gate/gate_service.py", "if mismatch:", "if False and mismatch:"
    ),
    Mutation(
        "delivery_assurance/gating/gate/gate_service.py",
        'if "runner_digest" in result and "runner_digest" not in scope:',
        "if False:",
    ),
    Mutation(
        "delivery_assurance/platform/digests.py",
        "file_digest(path)]",
        '"ignored"]',
    ),
    Mutation(
        "delivery_assurance/evidence/test_run/gateways/pytest_worker.py",
        'value = hashlib.file_digest(stream, "sha256").hexdigest()',
        "value = 'ignored'",
    ),
    *(
        Mutation(
            "delivery_assurance/gating/gate/gate_service.py",
            "if result.get(field) != expected",
            f"if field != {field!r} and result.get(field) != expected",
        )
        for field in ("candidate", "fingerprint", "environment", "artifact", "runner_digest")
    ),
)
ROOT = Path(__file__).resolve().parents[1]
PACKAGE = "delivery_assurance"


def run_properties(root: Path) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [
            sys.executable,
            "-m",
            "unittest",
            "discover",
            "-s",
            ".",
            "-p",
            "test_evidence_properties.py",
        ],
        cwd=root,
        text=True,
        capture_output=True,
        timeout=30,
        check=False,
    )


def main() -> int:
    with tempfile.TemporaryDirectory(prefix="assurance-mutations-") as directory:
        root = Path(directory)
        shutil.copytree(
            ROOT / PACKAGE, root / PACKAGE, ignore=shutil.ignore_patterns("__pycache__")
        )
        shutil.copyfile(
            ROOT / "tests" / "evidence" / "test_run" / "test_evidence_properties.py",
            root / "test_evidence_properties.py",
        )
        baseline = run_properties(root)
        if baseline.returncode:
            print(baseline.stderr, file=sys.stderr)
            return 1
        for mutation in MUTATIONS:
            path = root / mutation.module
            source = path.read_text(encoding="utf-8")
            if source.count(mutation.original) != 1:
                print(
                    f"mutation anchor changed in {mutation.module}: {mutation.original}",
                    file=sys.stderr,
                )
                return 1
            path.write_text(
                source.replace(mutation.original, mutation.replacement, 1), encoding="utf-8"
            )
            result = run_properties(root)
            path.write_text(source, encoding="utf-8")
            if result.returncode != 1 or "FAIL:" not in result.stderr or "ERROR:" in result.stderr:
                print(
                    f"mutation was not caught by an assertion: {mutation.original}", file=sys.stderr
                )
                print(result.stderr, file=sys.stderr)
                return 1
            print(f"caught mutation: {mutation.original}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
