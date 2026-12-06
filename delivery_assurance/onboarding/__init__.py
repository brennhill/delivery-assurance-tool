"""Onboarding: scaffold a first gated guarantee and diagnose a setup before the first gate run."""

from collections.abc import Callable


def commands() -> dict[str, Callable[[list[str]], int]]:
    """Command name to handler; each handler imports its command module only when run."""

    def _init(argv: list[str]) -> int:
        from .scaffold.scaffold_cli import scaffold_cli_main

        return scaffold_cli_main(argv)

    def _doctor(argv: list[str]) -> int:
        from .doctor.doctor_cli import doctor_cli_main

        return doctor_cli_main(argv)

    return {"init": _init, "doctor": _doctor}
