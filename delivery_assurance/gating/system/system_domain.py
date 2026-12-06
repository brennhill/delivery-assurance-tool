"""Rules of a system plan that need no filesystem or source-control access."""

from pathlib import PurePosixPath

from delivery_assurance.platform.documents import GateError


def prefixes(values: object, label: str) -> list[str]:
    """Return ``values`` when it lists normalized repository-relative path prefixes."""
    if not isinstance(values, list) or not all(
        isinstance(value, str)
        and value
        and "\\" not in value
        and "\x00" not in value
        and value == PurePosixPath(value).as_posix()
        and not value.startswith("/")
        and value != "."
        and ".." not in value.split("/")
        for value in values
    ):
        raise GateError(f"{label} must list normalized repository-relative path prefixes")
    return values
