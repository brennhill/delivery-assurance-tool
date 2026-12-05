"""Outcomes: admit owner-local Outcome Contracts, compile their TSF leaves and check their evidence."""

from collections.abc import Callable


def commands() -> dict[str, Callable[[list[str]], int]]:
    """Command name to handler; each handler imports its command module only when run."""

    def _outcomes(argv: list[str]) -> int:
        from .outcome_graph.outcome_graph_cli import outcome_graph_cli_main

        return outcome_graph_cli_main(argv)

    return {"outcomes": _outcomes}
