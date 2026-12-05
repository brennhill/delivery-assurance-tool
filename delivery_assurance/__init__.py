"""Gate delivery decisions on required Eclipse TSF evaluations.

Validators use the public contract re-exported here; commands start at ``delivery_assurance.cli``.
"""

from delivery_assurance.core import RESULTS_FILE, GateError
from delivery_assurance.policy import obligation_fingerprint

__all__ = ["RESULTS_FILE", "GateError", "main", "obligation_fingerprint"]


def main(argv: list[str] | None = None) -> int:
    from delivery_assurance.cli import main as cli_main  # noqa: PLC0415 — keep imports lazy.

    return cli_main(argv)
