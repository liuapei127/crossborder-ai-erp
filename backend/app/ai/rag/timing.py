"""Request-local stage durations in milliseconds, without text or user data."""
from contextlib import contextmanager
from contextvars import ContextVar
from time import perf_counter


_current: ContextVar[dict[str, float] | None] = ContextVar('rag_times', default=None)


@contextmanager
def measure():
    times = {}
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
        times[name] = times.get(name, 0.0) + (perf_counter() - start) * 1000
