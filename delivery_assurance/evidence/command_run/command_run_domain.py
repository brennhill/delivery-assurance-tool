"""Decide a command evaluation's outcome from its exit status and an optional JUnit testcase."""

PASSED = "passed"
FAILURE = "failure"
TESTCASE_OUTCOMES = (PASSED, FAILURE, "skipped", "error", "missing", "unreadable")
"""How a named JUnit testcase was observed; only ``passed`` and ``failure`` are verified."""


def command_verdict(
    *, is_completed: bool, exit_code: int | None, testcase_outcome: str | None
) -> tuple[str, str | None]:
    """Return the evaluation outcome and, unless it passed, a diagnostic detail.

    A command that timed out, hit the deadline or could not start is incomplete. With a JUnit
    testcase, that testcase decides: passed is a pass, a failure is a verified contradiction,
    and a skip, an error or a missing or unreadable report is incomplete. Without one, exit 0
    passes and any other exit status fails.
    """
    if not is_completed or exit_code is None:
        return "incomplete", "the command did not complete, inspect the command log"
    if testcase_outcome is None:
        return ("pass", None) if exit_code == 0 else ("fail", f"the command exited {exit_code}")
    if testcase_outcome == PASSED:
        return "pass", None
    if testcase_outcome == FAILURE:
        return "fail", "the JUnit testcase failed"
    return "incomplete", f"the JUnit testcase is {testcase_outcome}"
