"""Shared validation primitives: identifiers, strict JSON reading, and atomic publication."""

import datetime as dt
import json
import re
import tempfile
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Any, Never, TypeAlias

STABLE_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.:-]*")
FINGERPRINT = re.compile(r"sha256:[0-9a-f]{64}")
URL = re.compile(r"^https?://\S+$")
_ISO_DATE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
INCOMPLETE = 2
RESULTS_FILE = "DELIVERY_ASSURANCE_RESULTS_FILE"
"""Environment variable naming the fresh file trusted validators append results to."""
CONTRADICTION = 1

# TruDAG discovers a validator by comparing its signature with ``dict[str, yaml]``; this alias
# matches the pinned definition without importing TruDAG for other commands.
yaml: TypeAlias = str | int | float | bool | list["yaml"] | dict[str, "yaml"]  # noqa: PYI042


class GateError(ValueError):
    """An input or tool failure makes the decision incomplete."""


def matches(pattern: re.Pattern[str], value: object) -> bool:
    return isinstance(value, str) and pattern.fullmatch(value) is not None


def valid_date(text: object) -> bool:
    """Return whether ``text`` is a real calendar date written as YYYY-MM-DD."""
    if not isinstance(text, str) or not _ISO_DATE.match(text):
        return False
    try:
        dt.date.fromisoformat(text)
    except ValueError:
        return False
    return True


def nonblank_strings(values: object) -> bool:
    return isinstance(values, list) and all(
        isinstance(value, str) and value.strip() for value in values
    )


def _unique_object(pairs: list[tuple[str, object]]) -> dict[str, object]:
    obj = {}
    for key, value in pairs:
        if key in obj:
            raise ValueError("duplicate JSON object key")
        obj[key] = value
    return obj


def _invalid_number(_: str) -> Never:
    raise ValueError("non-finite number")


def parse_json(text: str) -> Any:
    """Parse JSON that rejects duplicate keys and non-finite numbers and keeps decimals exact."""
    return json.loads(
        text,
        object_pairs_hook=_unique_object,
        parse_float=Decimal,
        parse_constant=_invalid_number,
    )


def read_json(path: Path, label: str, *, max_bytes: int | None = None) -> Any:
    try:
        with path.open("rb") as stream:
            data = stream.read() if max_bytes is None else stream.read(max_bytes + 1)
    except OSError:
        raise GateError(f"could not read {label} {str(path)!r}") from None
    if max_bytes is not None and len(data) > max_bytes:
        raise GateError(f"{label} {str(path)!r} exceeds {max_bytes} bytes")
    try:
        return parse_json(data.decode("utf-8"))
    except (ValueError, InvalidOperation, RecursionError):
        raise GateError(f"invalid JSON in {label} {str(path)!r}") from None


def publish_text(path: Path, content: str) -> None:
    """Replace a text file after its complete contents have been written."""
    stream = tempfile.NamedTemporaryFile(  # noqa: SIM115 — closed below before publication.
        mode="w", encoding="utf-8", dir=path.parent, delete=False
    )
    temporary = Path(stream.name)
    try:
        with stream:
            stream.write(content)
        temporary.replace(path)
    finally:
        temporary.unlink(missing_ok=True)
