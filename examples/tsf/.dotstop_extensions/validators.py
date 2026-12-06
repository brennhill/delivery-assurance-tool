"""Synthetic example of a trusted validator reading an independently verified receipt."""

import json
import os
from pathlib import Path

from trudag.dotstop.core.validator import yaml


def example_readiness_receipt(
    configuration: dict[str, yaml],
) -> tuple[float, list[Exception | Warning]]:
    # The demo places this fixture here. A real validator verifies provenance and
    # the underlying evidence before treating an outcome as authoritative.
    receipt = json.loads(Path("verified-receipt.json").read_text(encoding="utf-8"))
    if receipt["id"] != configuration["id"]:
        raise ValueError("receipt is for another evaluation")
    if receipt["outcome"] not in ("pass", "fail", "skipped", "incomplete"):
        raise ValueError("invalid outcome")
    results = os.environ.get("DELIVERY_ASSURANCE_RESULTS_FILE")
    if results:
        with Path(results).open("a", encoding="utf-8") as output:
            output.write(json.dumps(receipt) + "\n")
    return float(receipt["outcome"] == "pass"), []
