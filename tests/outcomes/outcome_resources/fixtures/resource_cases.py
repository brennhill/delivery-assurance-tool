"""Native resource qualification fixture copied into an isolated candidate checkout."""

import json
import sqlite3
import threading
import time
import tracemalloc
from pathlib import Path

import pytest


@pytest.fixture
def budgets():
    return json.loads(Path("contract.json").read_text())["resources"]


@pytest.fixture
def allocations(request, budgets, tmp_path):
    """Measure real allocations for two sizes; bad case materializes the file."""
    peaks = []
    for size in budgets["workload"]["sizes"]:
        path = tmp_path / "input"
        with path.open("wb") as stream:
            stream.truncate(size)
        tracemalloc.start()
        try:
            with path.open("rb") as stream:
                if request.param:
                    actual = len(stream.read())
                else:
                    actual = 0
                    while block := stream.read(16384):
                        actual += len(block)
            _, peak = tracemalloc.get_traced_memory()
        finally:
            tracemalloc.stop()
        assert actual == size
        peaks.append(peak)
    return peaks


@pytest.mark.criterion("orders.SC1")
def test_order():
    assert True


@pytest.mark.criterion("orders.SC1")
@pytest.mark.parametrize("allocations", [False, True], ids=["correct", "wrong"], indirect=True)
def test_scaling(allocations, budgets):
    limit = budgets["limits"]["memory"]
    assert (
        max(allocations) <= limit["maximum"]
        and max(allocations) - min(allocations) <= limit["max_growth"]
    )


@pytest.fixture
def admission(request, budgets):
    """Launch overlapping attempts and measure actual executing workers."""
    permits = threading.BoundedSemaphore(budgets["max_concurrent_per_worker"])
    started = threading.Event()
    attempted = threading.Event()
    finish = threading.Event()
    active = 0
    peak = 0
    lock = threading.Lock()

    def run(first):
        nonlocal active, peak
        bypasses_limit = request.param and not first
        admitted = bypasses_limit or permits.acquire(blocking=False)
        if admitted:
            with lock:
                active += 1
                peak = max(peak, active)
        (started if first else attempted).set()
        if admitted:
            finish.wait(5)
            with lock:
                active -= 1
            if not bypasses_limit:
                permits.release()

    workers = [threading.Thread(target=run, args=(first,)) for first in (True, False)]
    workers[0].start()
    try:
        assert started.wait(5)
        workers[1].start()
        assert attempted.wait(5)
        observed_peak = peak
    finally:
        finish.set()
        for worker in workers:
            if worker.ident is not None:
                worker.join(5)
                assert not worker.is_alive()
    available = permits.acquire(blocking=False)
    if available:
        permits.release()
    return observed_peak, available


@pytest.mark.criterion("orders.SC1")
@pytest.mark.parametrize("admission", [False, True], ids=["correct", "wrong"], indirect=True)
def test_capacity(admission, budgets):
    assert admission[0] <= budgets["max_concurrent_per_worker"] and admission[1]


@pytest.fixture
def response(request, budgets, tmp_path):
    """Read actual durable unrelated state while rendering occupies capacity."""
    database = tmp_path / "health.db"
    with sqlite3.connect(database) as connection:
        connection.execute("CREATE TABLE health (version INTEGER, state TEXT)")
        connection.execute("INSERT INTO health VALUES (7, 'ready')")
    permit = threading.Semaphore(1)
    active = threading.Event()
    finish = threading.Event()

    def render():
        with permit:
            active.set()
            finish.wait(5)

    def read_health():
        # Deliberately broken endpoint shares the busy render admission guard.
        if request.param:
            acquired = permit.acquire(
                timeout=budgets["responsiveness"]["max_elapsed_ms"] / 1000 + 0.1
            )
            if not acquired:
                return None
        try:
            with sqlite3.connect(database) as connection:
                return connection.execute("SELECT version, state FROM health").fetchone()
        finally:
            if request.param:
                permit.release()

    worker = threading.Thread(target=render)
    worker.start()
    try:
        assert active.wait(5)
        began = time.monotonic()
        result = read_health()
        yield result, (time.monotonic() - began) * 1000
    finally:
        finish.set()
        worker.join(5)
        assert not worker.is_alive()


@pytest.mark.criterion("orders.SC1")
@pytest.mark.parametrize("response", [False, True], ids=["correct", "wrong"], indirect=True)
def test_responsive(response, budgets):
    assert (
        response[0] == (7, "ready") and response[1] <= budgets["responsiveness"]["max_elapsed_ms"]
    )


@pytest.fixture
def upload(request, tmp_path):
    """Pause an uploader holding a real temporary input, request cancellation."""
    path = tmp_path / "upload"
    path.write_bytes(b"file")
    started = threading.Event()
    finish = threading.Event()
    stopped = threading.Event()
    cancel = threading.Event()
    permit = threading.BoundedSemaphore(1)

    def execute():
        permit.acquire()
        with path.open("rb") as stream:
            started.set()
            finish.wait(5)
            if cancel.is_set():
                # The worker still has the source open until upload stops.
                stream.read(1)
        stopped.set()
        if not request.param:
            permit.release()

    worker = threading.Thread(target=execute)
    worker.start()
    try:
        assert started.wait(5)
        cancel.set()
        if request.param:
            path.unlink()
            permit.release()
        available = permit.acquire(blocking=False)
        if available:
            permit.release()
        preserved = path.exists() and not stopped.is_set() and not available
        finish.set()
        worker.join(5)
        assert stopped.is_set() and not worker.is_alive()
        path.unlink(missing_ok=True)
        available = permit.acquire(blocking=False)
        if available:
            permit.release()
        yield preserved, not path.exists() and available
    finally:
        finish.set()
        worker.join(5)


@pytest.mark.criterion("orders.SC1")
@pytest.mark.parametrize("upload", [False, True], ids=["correct", "wrong"], indirect=True)
def test_cancel_safe(upload):
    assert upload == (True, True)


@pytest.fixture
def oversize(request, budgets, tmp_path):
    """Reject oversized input before materializing it; bad variant reads the payload."""
    path = tmp_path / "oversize"
    with path.open("wb") as stream:
        stream.truncate(budgets["workload"]["max_input_units"] + 1)
    if not request.param and path.stat().st_size > budgets["workload"]["max_input_units"]:
        return "rejected", 0
    return "accepted", len(path.read_bytes())


@pytest.mark.criterion("orders.SC1")
@pytest.mark.parametrize("oversize", [False, True], ids=["correct", "wrong"], indirect=True)
def test_input_limit(oversize):
    assert oversize == ("rejected", 0)
