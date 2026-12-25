"""Select instrumentation at the application boundary."""

import os
from contextlib import AbstractContextManager, nullcontext
from types import TracebackType

from .recorder import record
from .replayer import replay
from .schema import Cassette


class EvalTraceSession:
    """Read EVALTRACE_MODE and EVALTRACE_CASSETTE when entering the session."""

    def __init__(self) -> None:
        self._context: AbstractContextManager[Cassette | None] | None = None

    def __enter__(self) -> Cassette | None:
        if self._context is not None:
            raise RuntimeError("EvalTraceSession is already active")
        mode = os.getenv("EVALTRACE_MODE", "off").strip().lower()
        path = os.getenv("EVALTRACE_CASSETTE", "")
        if mode not in ("off", "record", "replay"):
            raise ValueError("EVALTRACE_MODE must be record, replay, or off")
        if mode != "off" and not path.strip():
            raise ValueError(f"EVALTRACE_CASSETTE is required in {mode} mode")

        context: AbstractContextManager[Cassette | None]
        if mode == "record":
            context = record(path)
        elif mode == "replay":
            context = replay(path)
        else:
            context = nullcontext()
        result = context.__enter__()
        self._context = context
        return result

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        traceback: TracebackType | None,
    ) -> bool | None:
        context, self._context = self._context, None
        if context is None:
            raise RuntimeError("EvalTraceSession is not active")
        return context.__exit__(exc_type, exc, traceback)
