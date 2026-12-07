"""Work queue for leaf jobs and a registry of background (coordinator) jobs.

Two layers, so a coordinator can never deadlock on its own children:

* ``WorkQueue`` owns a bounded thread pool used **only** for leaf work (one
  Whisper/caption run for one video). Leaves never submit further work.
* ``JobRegistry`` runs coordinators (a single ``transcript`` job or a
  ``playlist``) in their own daemon threads, outside the pool. A coordinator
  submits leaves to the ``WorkQueue`` and waits for them; with one pool worker
  a 25-video playlist still makes progress.
"""

import contextlib
import dataclasses
import functools
import itertools
import secrets
import threading
from collections import deque
from collections.abc import Callable, Iterator
from concurrent.futures import Future, ThreadPoolExecutor
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any, Literal, TypeVar

from .errors import BusyError, InternalError, UserFacingError
from .logging_setup import logger

T = TypeVar("T")

ProgressFn = Callable[[str], None]
JobKind = Literal["transcript", "playlist"]
JobStatus = Literal["running", "done", "error"]


def _now() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds")


class WorkQueue:
    """Bounded pool for leaf work, deduplicated by key.

    ``run(key, fn)`` while a run with the same ``key`` is still in flight joins
    that run instead of starting a new one. Once it has finished, the next
    ``run`` with that key starts afresh, so the leaf callable is expected to
    recheck the cache itself (a finished run has usually just filled it).

    Each caller gets its **own** Future that mirrors the shared run. Cancelling
    it only detaches that caller: the shared run keeps going for the others,
    and also when the last caller has gone (it is not cancelled, so its result
    can still land in the cache).

    Limitation: progress reporting belongs to whoever created the run. A caller
    that joins an in-flight run gets the result, not a progress stream.

    Exceptions: a ``UserFacingError`` from the leaf reaches every caller as the
    same exception object. Any other exception is logged with its traceback and
    replaced by ``InternalError`` ("Internal error", code ``internal``).

    Backlog: with ``max_pending`` set, a *new* run is refused with ``BusyError``
    while that many runs are queued or running; joining an in-flight run is
    always allowed.
    """

    def __init__(self, max_concurrent: int, max_pending: int | None = None) -> None:
        if max_concurrent < 1:
            raise ValueError("max_concurrent must be at least 1")
        if max_pending is not None and max_pending < max_concurrent:
            raise ValueError("max_pending must be at least max_concurrent")
        self._pool = ThreadPoolExecutor(
            max_workers=max_concurrent, thread_name_prefix="mediascribe-leaf"
        )
        self._max_pending = max_pending
        self._lock = threading.Lock()
        self._inflight: dict[str, Future[Any]] = {}

    def run(self, key: str, fn: Callable[[], T]) -> "Future[T]":
        created = False
        with self._lock:
            shared = self._inflight.get(key)
            if shared is None or shared.done():
                if self._max_pending is not None:
                    pending = sum(1 for f in self._inflight.values() if not f.done())
                    if pending >= self._max_pending:
                        raise BusyError("Server is busy, try again later")
                try:
                    shared = self._pool.submit(self._guarded, fn)
                except RuntimeError:  # the pool has been shut down
                    raise BusyError("Server is shutting down") from None
                self._inflight[key] = shared
                created = True
        if created:
            # Outside the lock: a run that already finished calls back at once.
            shared.add_done_callback(functools.partial(self._forget, key))
        return _mirror(shared)

    def shutdown(self, wait: bool = True) -> None:
        self._pool.shutdown(wait=wait, cancel_futures=True)

    def _forget(self, key: str, fut: "Future[Any]") -> None:
        with self._lock:
            if self._inflight.get(key) is fut:
                del self._inflight[key]

    @staticmethod
    def _guarded(fn: Callable[[], T]) -> T:
        try:
            return fn()
        except UserFacingError:
            raise
        except Exception:
            logger.exception("Leaf job failed with an unexpected error")
            raise InternalError() from None


def _mirror(shared: "Future[T]") -> "Future[T]":
    """A per-caller Future that follows ``shared``; cancelling it leaves ``shared`` alone."""
    mine: Future[T] = Future()

    def copy(src: "Future[T]") -> None:
        if not mine.set_running_or_notify_cancel():
            return  # this caller cancelled; others are unaffected
        if src.cancelled():  # only on pool shutdown
            mine.set_exception(InternalError())
            return
        exc = src.exception()
        if exc is not None:
            mine.set_exception(exc)
        else:
            mine.set_result(src.result())

    shared.add_done_callback(copy)
    return mine


@dataclass
class JobState:
    job_id: str
    kind: JobKind
    status: JobStatus
    progress: str | None
    # Small summary only (transcript: video_id/mode/lang; playlist: an index),
    # never the full transcript text.
    result: dict[str, Any] | None
    error: str | None
    error_code: str | None
    started: str
    finished: str | None


class JobRegistry:
    """Background jobs, each a coordinator in its own daemon thread outside the pool.

    At most ``max_active`` jobs run at once (``BusyError`` otherwise). Finished
    jobs are kept for ``status`` lookups, at most ``retention`` of them; the
    oldest finished job is dropped first. Running jobs are bounded by
    ``max_active``, so memory stays bounded.
    """

    def __init__(self, max_active: int, retention: int = 100) -> None:
        self._max_active = max_active
        self._retention = retention
        self._lock = threading.Lock()
        self._jobs: dict[str, JobState] = {}
        self._finished: deque[str] = deque()
        self._running = 0
        self._closed = False
        self._seq = itertools.count(1)

    def start(self, kind: JobKind, fn: Callable[[ProgressFn], dict[str, Any]]) -> str:
        with self._lock:
            self._check_locked()
            job_id = secrets.token_hex(8)
            self._jobs[job_id] = JobState(
                job_id=job_id,
                kind=kind,
                status="running",
                progress=None,
                result=None,
                error=None,
                error_code=None,
                started=_now(),
                finished=None,
            )
            self._running += 1
        thread = threading.Thread(
            target=self._run,
            args=(job_id, fn),
            name=f"mediascribe-job-{next(self._seq)}",
            daemon=True,
        )
        try:
            thread.start()
        except BaseException:
            with self._lock:
                del self._jobs[job_id]
                self._running -= 1
            raise
        return job_id

    def check_capacity(self) -> None:
        """Raise ``BusyError`` now if ``start``/``reserve`` would be refused.

        Advisory (the slot is not held): lets callers refuse before slow work.
        """
        with self._lock:
            self._check_locked()

    @contextlib.contextmanager
    def reserve(self) -> Iterator[None]:
        """Hold one of the ``max_active`` slots for a coordinator that runs
        elsewhere (e.g. a Tasks-extension playlist), sharing the cap with jobs."""
        with self._lock:
            self._check_locked()
            self._running += 1
        try:
            yield
        finally:
            with self._lock:
                self._running -= 1

    def _check_locked(self) -> None:
        if self._closed:
            raise BusyError("Server is shutting down")
        if self._running >= self._max_active:
            raise BusyError("Server is busy, try again later")

    def shutdown(self) -> None:
        """Refuse new jobs. Running coordinators are daemon threads; their next
        leaf submission fails once the ``WorkQueue`` is shut down too."""
        with self._lock:
            self._closed = True

    def status(self, job_id: str) -> JobState | None:
        with self._lock:
            state = self._jobs.get(job_id)
            if state is None:
                return None
            result = dict(state.result) if state.result is not None else None
            return dataclasses.replace(state, result=result)

    def _set_progress(self, job_id: str, text: str) -> None:
        with self._lock:
            state = self._jobs.get(job_id)
            if state is not None and state.status == "running":
                state.progress = text

    def _run(self, job_id: str, fn: Callable[[ProgressFn], dict[str, Any]]) -> None:
        result: dict[str, Any] | None = None
        # Default covers BaseException (e.g. SystemExit): the slot is still freed.
        error: UserFacingError | None = InternalError()
        try:
            result = fn(lambda text: self._set_progress(job_id, text))
            error = None
        except UserFacingError as exc:
            error = exc
        except Exception:
            logger.exception("Job %s failed with an unexpected error", job_id)
        finally:
            self._finish(job_id, result, error)

    def _finish(
        self, job_id: str, result: dict[str, Any] | None, error: UserFacingError | None
    ) -> None:
        with self._lock:
            state = self._jobs[job_id]
            state.finished = _now()
            if error is None:
                state.status = "done"
                state.result = result
            else:
                state.status = "error"
                state.error = str(error)
                state.error_code = error.code
            self._running -= 1
            self._finished.append(job_id)
            while len(self._finished) > self._retention:
                self._jobs.pop(self._finished.popleft(), None)
