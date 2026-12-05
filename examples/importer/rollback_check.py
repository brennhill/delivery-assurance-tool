"""Check the real artifact's database after a write is rejected."""

import os
import sqlite3
import subprocess
import sys
from pathlib import Path

import pytest


@pytest.mark.criterion("importer.SC1")
def test_rollback(tmp_path: Path) -> None:
    database = tmp_path / "import.sqlite"
    artifact = os.environ["DELIVERY_ASSURANCE_TEST_ARTIFACT"]
    # This demo executes only its own disposable example artifact.
    result = subprocess.run(
        [sys.executable, artifact, str(database)],
        check=False,
        timeout=10,
    )
    if result.returncode != 1:
        pytest.fail(f"expected a rejected row, got exit {result.returncode}")
    with sqlite3.connect(database) as connection:
        assert connection.execute("SELECT id FROM rows").fetchall() == []  # noqa: S101
        assert connection.execute("SELECT id FROM metadata").fetchall() == [(1,)]  # noqa: S101
