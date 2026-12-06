"""Exhaustively check a finite lease model for commits by expired workers."""

from collections import deque
from dataclasses import dataclass


@dataclass(frozen=True)
class State:
    owner: int | None
    expired: frozenset[int]


def find_counterexample(workers: int, *, enforce_lease: bool) -> tuple[str, ...] | None:
    """Return a shortest violating trace, or None after exploring all reachable states."""
    initial = State(None, frozenset())
    pending: deque[tuple[State, tuple[str, ...]]] = deque([(initial, ())])
    visited = {initial}
    while pending:
        state, trace = pending.popleft()
        for worker in state.expired:
            if not enforce_lease or state.owner == worker:
                return (*trace, f"worker {worker} commits")
        for after, action in transitions(state, workers):
            if after not in visited:
                visited.add(after)
                pending.append((after, (*trace, action)))
    return None


def transitions(state: State, workers: int) -> list[tuple[State, str]]:
    if state.owner is not None:
        return [(State(None, state.expired | {state.owner}), f"lease {state.owner} expires")]
    return [
        (State(worker, state.expired), f"grant lease to worker {worker}")
        for worker in range(workers)
        if worker not in state.expired
    ]
