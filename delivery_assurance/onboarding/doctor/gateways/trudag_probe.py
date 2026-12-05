"""Ask the TruDAG executable and its interpreter what they can run, without changing anything."""

import json
import os
import tempfile
from dataclasses import dataclass
from pathlib import Path

from delivery_assurance.platform.documents import GateError
from delivery_assurance.platform.process import (
    OutputTooLargeError,
    ProcessRequest,
    read_bounded,
    run_process,
)

TRUDAG_PROBE_OUTPUT_LIMIT_BYTES = 256 * 1024
# Runs in trudag's interpreter: print that environment's entry points in one validator group.
_LIST_ENTRY_POINTS = (
    "import importlib.metadata as m, json, sys; "
    "print(json.dumps({e.name: e.value for e in m.entry_points(group=sys.argv[1])}))"
)


@dataclass(frozen=True)
class TruDagProbe:
    timeout_seconds: int

    def _output(self, command: tuple[str, ...], name: str) -> str:
        # An empty working directory keeps the interpreter from importing files beside the caller.
        with tempfile.TemporaryDirectory(prefix="delivery-assurance-doctor-") as temporary:
            directory = Path(temporary)
            stdout, stderr = directory / "stdout.log", directory / "stderr.log"
            outcome = run_process(
                ProcessRequest(command, directory, stdout, self.timeout_seconds, stderr_log=stderr)
            )
            if not outcome.succeeded:
                raise GateError(outcome.describe(name))
            try:
                return os.fsdecode(read_bounded(stdout, TRUDAG_PROBE_OUTPUT_LIMIT_BYTES))
            except OutputTooLargeError as error:
                raise GateError(f"{name} output: {error}") from None

    def version(self, executable: str) -> str:
        output = self._output((executable, "--version"), "trudag --version")
        lines = [line.strip() for line in output.splitlines() if line.strip()]
        if not lines:
            raise GateError("trudag --version printed nothing")
        return lines[0]

    def entry_points(self, interpreter: tuple[str, ...], group: str) -> dict[str, str]:
        output = self._output(
            (*interpreter, "-c", _LIST_ENTRY_POINTS, group), f"{interpreter[0]} -c"
        )
        try:
            listed = json.loads(output)
        except ValueError:
            raise GateError(f"{interpreter[0]} printed an unreadable entry point list") from None
        if not isinstance(listed, dict) or not all(
            isinstance(key, str) and isinstance(value, str) for key, value in listed.items()
        ):
            raise GateError(f"{interpreter[0]} printed an unreadable entry point list")
        return listed
