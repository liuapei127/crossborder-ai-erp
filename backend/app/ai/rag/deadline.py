"""Bound caller wait for read-only retrieval. A late worker keeps its slot until it exits."""
from concurrent.futures import ThreadPoolExecutor
from contextvars import ContextVar
from threading import BoundedSemaphore, Lock
from time import perf_counter
from typing import Callable

from app.core.config import settings


_deadline: ContextVar[float | None] = ContextVar("rag_deadline", default=None)


def expired() -> bool:
    end = _deadline.get()
    return end is not None and perf_counter() >= end


def remaining(limit: float) -> float:
    end = _deadline.get()
    if end is None:
        return limit
    seconds = end - perf_counter()
    if seconds <= 0:
        raise TimeoutError("Retrieval deadline expired")
    return min(limit, seconds)


class ReadBudget:
    def __init__(self, capacity: int):
        self._workers = ThreadPoolExecutor(max_workers=capacity, thread_name_prefix="rag-read")
        self._slots = BoundedSemaphore(capacity)
        self._lock = Lock()
        self._timeouts = self._busy = self._active = 0

    def metrics(self) -> dict[str, int]:
        with self._lock:
            return {"read_timeouts": self._timeouts, "read_rejections": self._busy,
                    "active_reads": self._active}

    def _release(self, _future=None):
        with self._lock:
            self._active -= 1
        self._slots.release()

    def call(self, read: Callable[[], dict], deadline: float | None = None) -> dict:
        end = perf_counter() + settings.rag_lookup_timeout_seconds
        if deadline is not None:
            end = min(end, deadline)

        def run():
            token = _deadline.set(end)
            try:
                remaining(1)
                return read()
            finally:
                _deadline.reset(token)

        try:
            if end <= perf_counter():
                raise TimeoutError
            if not self._slots.acquire(blocking=False):
                with self._lock:
                    self._busy += 1
                raise ConnectionError("Retrieval capacity exhausted")
            with self._lock:
                self._active += 1
            try:
                task = self._workers.submit(run)
            except BaseException:
                self._release()
                raise
            task.add_done_callback(self._release)
            try:
                result = task.result(timeout=max(0, end - perf_counter()))
                if perf_counter() >= end:
                    raise TimeoutError
                return result
            except TimeoutError:
                task.cancel()
                raise
        except TimeoutError:
            with self._lock:
                self._timeouts += 1
            raise


# Leave headroom for local reads while the vector queue is occupied.
reads = ReadBudget(max(16, 2 * settings.rag_search_concurrency))
