"""Traceability: success criteria in documents, linked to tests and TSF graph items."""

from collections.abc import Callable


def commands() -> dict[str, Callable[[list[str]], int]]:
    """Command name to handler; each handler imports its command module only when run."""

    def _criteria(argv: list[str]) -> int:
        from .criterion.criterion_cli import criterion_cli_main

        return criterion_cli_main(argv)

    def _refresh(argv: list[str]) -> int:
        from .graph.graph_cli import graph_cli_main

        return graph_cli_main(argv)

    return {"criteria": _criteria, "refresh": _refresh}
