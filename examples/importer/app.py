"""A small SQLite importer used by the executable assurance example."""

import sqlite3
import sys
from pathlib import Path


def import_rejected_row(path: Path) -> int:
    with sqlite3.connect(path) as database:
        database.executescript(
            "CREATE TABLE rows (id INTEGER PRIMARY KEY);"
            "CREATE TABLE metadata (id INTEGER PRIMARY KEY);"
            "INSERT INTO metadata VALUES (1);"
        )
        try:
            with database:
                database.execute("INSERT INTO rows VALUES (1)")
                database.execute("INSERT INTO metadata VALUES (1)")
        except sqlite3.IntegrityError:
            return 1
    return 0


if __name__ == "__main__":
    sys.exit(import_rejected_row(Path(sys.argv[1])))
