"""Fingerprint declared input files and directory trees."""

import hashlib
import json
import os
from pathlib import Path

from delivery_assurance.platform.documents import GateError


def file_digest(path: Path) -> str:
    with path.open("rb") as stream:
        return "sha256:" + hashlib.file_digest(stream, "sha256").hexdigest()


def _fail_walk(error: OSError) -> None:
    raise error


def input_digest(root: Path, inputs: tuple[str, ...]) -> str:
    """Fingerprint a closure of checkout-relative files and directory trees.

    Directories are walked recursively, skipping `.git`, `__pycache__`, `.pytest_cache` and
    `.pyc` files. Inputs must stay inside `root`; directory symlinks are refused.
    """
    files: set[Path] = set()
    for name in inputs:
        path = root / name
        if not path.resolve().is_relative_to(root.resolve()) or not path.exists():
            raise GateError(f"invalid input {name!r}")
        if path.is_dir():
            for directory, children, names in os.walk(path, onerror=_fail_walk):
                for child in children:
                    if (Path(directory) / child).is_symlink():
                        raise GateError(
                            f"input directory symlink is unsupported: {Path(directory) / child}"
                        )
                children[:] = [
                    child
                    for child in children
                    if child
                    not in {
                        ".git",
                        "__pycache__",
                        ".pytest_cache",
                    }
                ]
                files.update(Path(directory) / file for file in names if not file.endswith(".pyc"))
        else:
            files.add(path)
    digest = hashlib.sha256()
    for path in sorted(files):
        if not path.resolve().is_relative_to(root.resolve()):
            raise GateError(f"input escapes its root: {path}")
        if not path.is_file():
            raise GateError(f"input is not a regular file: {path}")
        digest.update(json.dumps([str(path.relative_to(root)), file_digest(path)]).encode("utf-8"))
    return "sha256:" + digest.hexdigest()
