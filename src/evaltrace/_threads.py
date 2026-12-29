"""Carry EvalTrace bindings across standard thread-pool submission boundaries."""

from collections.abc import Callable, Iterator
from concurrent.futures import Future, ThreadPoolExecutor
from contextlib import contextmanager
from contextvars import ContextVar
from functools import wraps
from threading import Lock
from typing import Any, TypeVar

_T = TypeVar("_T")
_lock = Lock()
_users = 0
_hook = None


def _wrap_submit(submit: Callable[..., Future[Any]]) -> Callable[..., Future[Any]]:
    from .recorder import _active
    from .replayer import _active_replay

    @wraps(submit)
    def submit_with_session(
        pool: ThreadPoolExecutor, fn: Callable[..., Any], /, *args: Any, **kwargs: Any
    ) -> Future[Any]:
        recording, player = _active.get(), _active_replay.get()
        if recording is None and player is None:
            return submit(pool, fn, *args, **kwargs)

        def run() -> Any:
            # Bind only our variables. Do not copy unrelated application context.
            rec_token = _active.set(recording)
            replay_token = _active_replay.set(player)
            try:
                return fn(*args, **kwargs)
            finally:
                _active_replay.reset(replay_token)
                _active.reset(rec_token)

        return submit(pool, run)

    return submit_with_session


@contextmanager
def bind_session(variable: ContextVar[_T], session: _T) -> Iterator[None]:
    """Scope the submit hook across overlapping sessions, never sharing a session globally."""
    global _users, _hook
    with _lock:
        if not _users:
            _hook = _wrap_submit(ThreadPoolExecutor.submit)
            ThreadPoolExecutor.submit = _hook
        _users += 1
    token = variable.set(session)
    try:
        yield
    finally:
        variable.reset(token)
        with _lock:
            _users -= 1
            if not _users:
                if ThreadPoolExecutor.submit is _hook:
                    ThreadPoolExecutor.submit = _hook.__wrapped__
                _hook = None
