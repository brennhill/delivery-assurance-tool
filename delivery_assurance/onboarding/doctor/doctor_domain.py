"""Doctor check outcomes and the pure rules behind them."""

import re
import shlex
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from pathlib import PurePath
from types import MappingProxyType

VALIDATOR_GROUP = "trustable.validator.plugins"
# Each validator module TruDAG must load, by entry point name, as pyproject.toml declares them.
VALIDATORS: Mapping[str, str] = MappingProxyType(
    {
        "delivery_assurance": "delivery_assurance.evidence.test_run.test_run_validator",
        "delivery_assurance_command": (
            "delivery_assurance.evidence.command_run.command_run_validator"
        ),
    }
)
INSTALL_FIX = "install delivery-assurance-tool into trudag's environment"
GRAPH_FILE = ".dotstop.dot"
_SHELLS = frozenset({"sh", "bash", "dash"})
# pip writes this two-line launcher when the interpreter path is too long for a shebang.
_EXEC_LINE = re.compile(r"""^'''exec' (?P<interpreter>.+?) "\$0" "\$@"\s*$""")


@dataclass(frozen=True)
class CheckResult:
    """One doctor check: ``fix`` is None exactly when the check found no problem."""

    check: str
    detail: str
    fix: str | None = None

    @property
    def is_ok(self) -> bool:
        return self.fix is None


def ok(check: str, detail: str) -> CheckResult:
    return CheckResult(check, detail)


def problem(check: str, detail: str, fix: str) -> CheckResult:
    return CheckResult(check, detail, fix)


def launcher_interpreter(head: str) -> tuple[str, ...] | None:
    """Return the interpreter command a script's first lines name, or None when there is none."""
    lines = head.splitlines()
    if not lines or not lines[0].startswith("#!"):
        return None
    command = tuple(lines[0][2:].split())
    if not command:
        return None
    if PurePath(command[0]).name in _SHELLS and len(lines) > 1:
        launcher = _EXEC_LINE.match(lines[1])
        if launcher is not None:
            try:
                return tuple(shlex.split(launcher["interpreter"])) or None
            except ValueError:
                return None
    return command


def missing_validators(entry_points: Mapping[str, str]) -> list[str]:
    """Return the validator entry point names that are absent or point at another module."""
    return [name for name, module in VALIDATORS.items() if entry_points.get(name) != module]


def missing_items(required: Iterable[str], present: set[str]) -> list[str]:
    return sorted(ident for ident in required if ident not in present)


def is_item_path(path: str) -> bool:
    """Whether a changed path is a graph item or the graph itself, which ``trudag score`` reads."""
    name = PurePath(path).name
    return name == GRAPH_FILE or name.endswith(".md")
