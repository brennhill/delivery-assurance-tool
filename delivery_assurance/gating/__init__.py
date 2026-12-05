"""Gating: decide merges and releases from required evaluations, policies and system plans."""

from collections.abc import Callable


def commands() -> dict[str, Callable[[list[str]], int]]:
    """Command name to handler; each handler imports its command module only when run."""

    def _gate(argv: list[str]) -> int:
        from .gate.gate_cli import gate_cli_main

        return gate_cli_main(argv)

    def _systems(argv: list[str]) -> int:
        from .system.system_cli import system_cli_main

        return system_cli_main(argv)

    def _policy_diff(argv: list[str]) -> int:
        from .policy_change.policy_change_cli import policy_change_cli_main

        return policy_change_cli_main(argv)

    def _verify_decision(argv: list[str]) -> int:
        from .attestation.attestation_cli import attestation_cli_main

        return attestation_cli_main(argv)

    return {
        "": _gate,
        "systems": _systems,
        "policy-diff": _policy_diff,
        "verify-decision": _verify_decision,
    }
