"""Evidence: produce and check the records a gate trusts."""

from collections.abc import Callable


def commands() -> dict[str, Callable[[list[str]], int]]:
    """Command name to handler; each handler imports its command module only when run."""

    def _pytest_evidence(argv: list[str]) -> int:
        if argv[:1] == ["sensitivity"]:
            from .sensitivity.sensitivity_cli import sensitivity_cli_main

            return sensitivity_cli_main(argv[1:])
        from .test_run.test_run_cli import test_run_cli_main

        return test_run_cli_main(argv)

    def _fingerprints(argv: list[str]) -> int:
        from .fingerprint.fingerprint_cli import fingerprint_cli_main

        return fingerprint_cli_main(argv)

    def _evidence(argv: list[str]) -> int:
        from .command_run.command_run_cli import command_run_cli_main

        return command_run_cli_main(argv)

    def _tlc(argv: list[str]) -> int:
        from .tlc_run.tlc_run_cli import tlc_run_cli_main

        return tlc_run_cli_main(argv)

    return {
        "pytest-evidence": _pytest_evidence,
        "fingerprints": _fingerprints,
        "evidence": _evidence,
        "tlc": _tlc,
    }
