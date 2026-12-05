"""Command-line entry point: dispatch each command to the context that owns it."""

import sys
from collections.abc import Callable

from delivery_assurance import evidence, gating, onboarding, outcomes, traceability
from delivery_assurance.platform.documents import INCOMPLETE
from delivery_assurance.platform.release import tool_version


def _commands() -> dict[str, Callable[[list[str]], int]]:
    return {
        **gating.commands(),
        **evidence.commands(),
        **traceability.commands(),
        **onboarding.commands(),
        **outcomes.commands(),
    }


def main(argv: list[str] | None = None) -> int:
    argv = sys.argv[1:] if argv is None else argv
    if argv[:1] in (["--version"], ["-V"]):
        print(f"delivery-assurance {tool_version()}")
        return 0
    commands = _commands()
    named = sorted(name for name in commands if name)
    if argv and argv[0] in named:
        return commands[argv[0]](argv[1:])
    if argv and not argv[0].startswith("-"):
        print(
            f"delivery-assurance: unknown command {argv[0]!r}; "
            f"use one of {', '.join(named)} or gate options (see --help)",
            file=sys.stderr,
        )
        return INCOMPLETE
    return commands[""](argv)
