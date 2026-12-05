"""Launch the evaluation's command with a streamed log, its timeout and the command deadline."""

from dataclasses import dataclass, field

from delivery_assurance.platform.process import (
    UNLIMITED,
    Deadline,
    ProcessRequest,
    ProcessResult,
    run_process,
)


@dataclass(frozen=True)
class CommandProcess:
    deadline: Deadline = field(default=UNLIMITED, compare=False)

    def __call__(self, request: ProcessRequest) -> ProcessResult:
        return run_process(request, self.deadline)
