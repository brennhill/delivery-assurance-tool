"""The installed release of this tool."""

from importlib.metadata import PackageNotFoundError, version

DISTRIBUTION = "delivery-assurance-tool"


def tool_version() -> str:
    """Return the installed version, or ``unknown`` when running from an uninstalled tree."""
    try:
        return version(DISTRIBUTION)
    except PackageNotFoundError:
        return "unknown"
