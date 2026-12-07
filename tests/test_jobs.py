import threading
import time
from collections.abc import Iterator
from typing import Any

import pytest

from mediascribe_mcp.errors import BusyError, NotAvailableError, UserFacingError
from mediascribe_mcp.jobs import JobRegistry, JobState, ProgressFn, WorkQueue

WAIT = 5.0


@pytest.fixture
def queue() -> Iterator[WorkQueue]:
    q = WorkQueue(1)
    yield q
    q.shutdown()


def wait_finished(reg: JobRegistry, job_id: str, timeout: float = WAIT) -> JobState:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        st = reg.status(job_id)
        assert st is not None
        if st.status != "running":
            return st
        time.sleep(0.005)
    raise AssertionError("job did not finish in time")


# --- WorkQueue ---------------------------------------------------------------


def test_same_key_runs_once(queue: WorkQueue) -> None:
    calls = 0
    release = threading.Event()

    def fn() -> str:
        nonlocal calls
        calls += 1
        assert release.wait(WAIT)
        return "result"

    f1 = queue.run("k", fn)
    f2 = queue.run("k", fn)
    release.set()
    assert f1.result(timeout=WAIT) == "result"
    assert f2.result(timeout=WAIT) == "result"
    assert calls == 1


def test_same_key_after_finish_runs_again(queue: WorkQueue) -> None:
    calls = 0

    def fn() -> int:
        nonlocal calls
        calls += 1
        return calls

    assert queue.run("k", fn).result(timeout=WAIT) == 1
    assert queue.run("k", fn).result(timeout=WAIT) == 2


def test_concurrency_limit(queue: WorkQueue) -> None:
    first_started = threading.Event()
    release_first = threading.Event()
    second_started = threading.Event()

    def first() -> None:
        first_started.set()
        assert release_first.wait(WAIT)

    def second() -> None:
        second_started.set()

    f1 = queue.run("a", first)
    f2 = queue.run("b", second)
    assert first_started.wait(WAIT)
    assert not second_started.wait(0.05)
    release_first.set()
    f1.result(timeout=WAIT)
    f2.result(timeout=WAIT)
    assert second_started.is_set()


def test_leaf_runs_in_pool_thread(queue: WorkQueue) -> None:
    name = queue.run("k", lambda: threading.current_thread().name).result(timeout=WAIT)
    assert name.startswith("mediascribe-leaf")


def test_user_error_propagates_to_all_awaiters(queue: WorkQueue) -> None:
    release = threading.Event()

    def fn() -> None:
        assert release.wait(WAIT)
        raise NotAvailableError("gone")

    f1 = queue.run("k", fn)
    f2 = queue.run("k", fn)
    release.set()
    e1 = f1.exception(timeout=WAIT)
    e2 = f2.exception(timeout=WAIT)
    assert isinstance(e1, NotAvailableError)
    assert e1 is e2


def test_internal_leaf_error_masked(queue: WorkQueue, caplog: pytest.LogCaptureFixture) -> None:
    def fn() -> None:
        raise ValueError("/secret/path")

    exc = queue.run("k", fn).exception(timeout=WAIT)
    assert isinstance(exc, UserFacingError)
    assert exc.code == "internal"
    assert str(exc) == "Internal error"
    assert "/secret/path" not in str(exc)
    assert exc.__cause__ is None and exc.__suppress_context__


def test_cancel_one_awaiter_keeps_shared_leaf(queue: WorkQueue) -> None:
    started = threading.Event()
    release = threading.Event()
    calls = 0

    def fn() -> str:
        nonlocal calls
        calls += 1
        started.set()
        assert release.wait(WAIT)
        return "ok"

    f1 = queue.run("k", fn)
    f2 = queue.run("k", fn)
    assert started.wait(WAIT)
    assert f1.cancel()
    release.set()
    assert f2.result(timeout=WAIT) == "ok"
    assert calls == 1


def test_cancel_queued_awaiter_does_not_cancel_leaf(queue: WorkQueue) -> None:
    release = threading.Event()
    leaf_ran = threading.Event()

    queue.run("blocker", lambda: release.wait(WAIT))
    waiting = queue.run("k", leaf_ran.set)  # queued behind blocker
    assert waiting.cancel()
    release.set()
    # The last awaiter left, but the leaf still runs (it may fill the cache).
    assert leaf_ran.wait(WAIT)


# --- JobRegistry -------------------------------------------------------------


def test_coordinator_outside_pool(queue: WorkQueue) -> None:
    """B1: with one worker the coordinator must not take the only pool slot."""
    reg = JobRegistry(10)
    leaf_threads: set[str] = set()

    def leaf() -> int:
        leaf_threads.add(threading.current_thread().name)
        return 1

    def coordinator(progress: ProgressFn) -> dict[str, Any]:
        done = 0
        for i in range(25):
            done += queue.run(f"v{i}", leaf).result(timeout=5)
            progress(f"{i + 1}/25")
        return {"videos": done}

    t0 = time.monotonic()
    job_id = reg.start("playlist", coordinator)
    st = wait_finished(reg, job_id, timeout=10)
    assert time.monotonic() - t0 < 10
    assert st.status == "done", st.error
    assert st.result == {"videos": 25}
    assert st.progress == "25/25"
    assert st.finished is not None
    assert all(n.startswith("mediascribe-leaf") for n in leaf_threads)


def test_progress_visible_while_running() -> None:
    reg = JobRegistry(10)
    reported = threading.Event()
    release = threading.Event()

    def fn(progress: ProgressFn) -> dict[str, Any]:
        progress("halfway")
        reported.set()
        assert release.wait(WAIT)
        return {"video_id": "abc", "mode": "captions", "lang": "en"}

    job_id = reg.start("transcript", fn)
    assert reported.wait(WAIT)
    st = reg.status(job_id)
    assert st is not None
    assert (st.status, st.progress, st.kind, st.finished) == (
        "running",
        "halfway",
        "transcript",
        None,
    )
    release.set()
    st = wait_finished(reg, job_id)
    assert st.status == "done"
    assert st.result == {"video_id": "abc", "mode": "captions", "lang": "en"}


def test_active_limit() -> None:
    reg = JobRegistry(1)
    release = threading.Event()

    def blocked(progress: ProgressFn) -> dict[str, Any]:
        assert release.wait(WAIT)
        return {}

    first = reg.start("transcript", blocked)
    with pytest.raises(BusyError, match="Server is busy, try again later"):
        reg.start("transcript", blocked)
    release.set()
    wait_finished(reg, first)
    # Slot freed: a new job is accepted again.
    wait_finished(reg, reg.start("transcript", lambda p: {}))


def test_internal_error_masked(caplog: pytest.LogCaptureFixture) -> None:
    reg = JobRegistry(10)

    def fn(progress: ProgressFn) -> dict[str, Any]:
        raise ValueError("/secret/path")

    with caplog.at_level("ERROR", logger="mediascribe_mcp"):
        st = wait_finished(reg, reg.start("transcript", fn))
    assert st.status == "error"
    assert st.error == "Internal error"
    assert st.error_code == "internal"
    assert st.result is None
    assert "/secret/path" not in repr(st)
    assert any(r.exc_info or r.exc_text for r in caplog.records)


def test_user_error_code_kept() -> None:
    reg = JobRegistry(10)

    def fn(progress: ProgressFn) -> dict[str, Any]:
        raise NotAvailableError("x")

    st = wait_finished(reg, reg.start("transcript", fn))
    assert (st.status, st.error, st.error_code) == ("error", "x", "not_available")


def test_retention() -> None:
    reg = JobRegistry(10, retention=100)
    ids = [reg.start("transcript", lambda p: {}) for _ in range(5)]
    for job_id in ids:
        wait_finished(reg, job_id)
    for _ in range(100):
        wait_finished(reg, reg.start("transcript", lambda p: {}))
    assert reg.status(ids[0]) is None
    assert reg.status(ids[4]) is None


def test_status_returns_snapshot() -> None:
    reg = JobRegistry(10)
    job_id = reg.start("transcript", lambda p: {"video_id": "a"})
    st = wait_finished(reg, job_id)
    assert st.result is not None
    st.result["video_id"] = "mutated"
    st.status = "error"
    again = reg.status(job_id)
    assert again is not None
    assert again.status == "done" and again.result == {"video_id": "a"}


def test_unknown_job() -> None:
    assert JobRegistry(10).status("nope") is None


def test_run_after_shutdown_is_user_facing() -> None:
    from mediascribe_mcp.errors import BusyError

    q = WorkQueue(1)
    q.shutdown()
    with pytest.raises(BusyError):
        q.run("k", lambda: 1)


def test_registry_refuses_after_shutdown() -> None:
    from mediascribe_mcp.errors import BusyError

    reg = JobRegistry(max_active=2)
    reg.shutdown()
    with pytest.raises(BusyError):
        reg.start("transcript", lambda progress: {})


def test_check_capacity_and_reserve_share_the_cap() -> None:
    reg = JobRegistry(max_active=1)
    reg.check_capacity()
    with reg.reserve():
        with pytest.raises(BusyError):
            reg.check_capacity()
        with pytest.raises(BusyError):
            reg.start("playlist", lambda progress: {})
    reg.check_capacity()  # slot released
    reg.shutdown()
    with pytest.raises(BusyError):
        reg.check_capacity()


def test_backlog_cap_refuses_new_runs_but_allows_joining() -> None:
    q = WorkQueue(1, max_pending=2)
    gate = threading.Event()
    try:
        a = q.run("a", gate.wait)
        b = q.run("b", gate.wait)
        with pytest.raises(BusyError):
            q.run("c", lambda: True)
        joined = q.run("a", lambda: False)  # joins the in-flight run, not refused
        gate.set()
        assert a.result(WAIT) is True and b.result(WAIT) is True
        assert joined.result(WAIT) is True
        assert q.run("c", lambda: "ok").result(WAIT) == "ok"  # capacity is back
    finally:
        gate.set()
        q.shutdown()


def test_backlog_cap_validation() -> None:
    with pytest.raises(ValueError):
        WorkQueue(2, max_pending=1)


def test_leaf_queue_limit() -> None:
    from mediascribe_mcp.config import load_settings
    from mediascribe_mcp.server import leaf_queue_limit

    s = load_settings({"MEDIASCRIBE_MAX_ACTIVE_JOBS": "10", "MEDIASCRIBE_MAX_CONCURRENT_JOBS": "2"})
    assert leaf_queue_limit(s) == 18
