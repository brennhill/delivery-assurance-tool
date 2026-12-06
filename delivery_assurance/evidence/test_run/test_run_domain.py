"""Combine the outcomes of repeated runs of one pytest evaluation into its recorded outcome."""

from dataclasses import dataclass

OUTCOMES = ("pass", "fail", "skipped", "incomplete")


@dataclass(frozen=True)
class RunOutcome:
    outcome: str
    detail: str | None = None


def combine_runs(runs: list[RunOutcome]) -> RunOutcome:
    """Return the evaluation outcome for one or more consecutive runs of the same test.

    A single run keeps its own outcome. Repeated runs pass only when every run passed, and are a
    verified contradiction only when every run failed by assertion. Any mix of outcomes, or any
    skipped or incomplete run, is incomplete, so a flaky test can neither pass nor fail the gate.
    """
    if not runs:
        return RunOutcome("incomplete", "no pytest run was recorded")
    if len(runs) == 1:
        return runs[0]
    outcomes = {run.outcome for run in runs}
    if outcomes in ({"pass"}, {"fail"}):
        return RunOutcome(runs[0].outcome)
    passed = sum(run.outcome == "pass" for run in runs)
    message = f"flaky: {passed} of {len(runs)} runs passed"
    for number, run in enumerate(runs, 1):
        if run.outcome not in ("pass", "fail"):
            reason = f": {run.detail}" if run.detail else ""
            message += f" (run {number} {run.outcome}{reason})"
            break
    return RunOutcome("incomplete", message)


def run_directory_name(number: int, total: int) -> str:
    """Return where run ``number`` of ``total`` keeps its log and observation, relative to the run.

    A single run writes into the run directory itself; repeated runs each get ``run-<number>``.
    """
    return "." if total == 1 else f"run-{number}"
