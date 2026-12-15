"""Request-local stage durations in milliseconds, without text or user data."""
from contextlib import contextmanager
from contextvars import ContextVar
from threading import Lock
from time import perf_counter


_current: ContextVar[dict[str, float] | None] = ContextVar('rag_times', default=None)


class _Timing(dict[str, float]):
    """Thread-safe accumulator shared by a request's Milvus workers."""
    lock = Lock()


def _add(times: dict[str, float], name: str, duration: float) -> None:
    lock = getattr(times, "lock", None)
    if lock is None:
        times[name] = times.get(name, 0.0) + duration
        return
    with lock:
        times[name] = times.get(name, 0.0) + duration


@contextmanager
def measure():
    times = _Timing()
    token = _current.set(times)
    try:
        yield times
    finally:
        _current.reset(token)


@contextmanager
def stage(name: str):
    times = _current.get()
    if times is None:
        yield
        return
    start = perf_counter()
    try:
        yield
    finally:
        _add(times, name, (perf_counter() - start) * 1000)
