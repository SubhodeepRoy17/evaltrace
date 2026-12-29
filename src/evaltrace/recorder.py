"""Capture tool calls in the current execution context."""

import inspect
from _thread import LockType
from collections.abc import Callable, Iterator, Mapping
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field
from functools import wraps
from pathlib import Path
from threading import Lock
from time import perf_counter_ns
from typing import Any, ParamSpec, TypeVar, cast, overload

from pydantic import JsonValue

from ._threads import bind_session
from .policy import Policy, project_policy
from .privacy import (
    Redactor,
    _Patterns,
    fingerprint_key,
    sanitize,
    snapshot_arguments,
    redact as redact,
)
from .replayer import _active_replay
from .schema import Cassette, CassetteMetadata, ToolCallEvent, save_json

_P = ParamSpec("_P")
_R = TypeVar("_R")
_Metadata = Mapping[str, Any] | Callable[..., Mapping[str, Any]]


@dataclass(slots=True)
class _Recording:
    cassette: Cassette
    patterns: _Patterns
    key: bytes | None = field(repr=False)
    lock: LockType = field(default_factory=Lock)
    pending: set[str] = field(default_factory=set)
    closed: bool = False

    def finish(self, path: str | Path, *, failed: bool = False) -> None:
        # Copied contexts can outlive their owner. Never persist an unfinished
        # call as a successful null result or wait for a suspended child here.
        with self.lock:
            self.closed = True
            if self.pending:
                events = self.cassette.events
                events[:] = [event for event in events if event.id not in self.pending]
        if not (failed and Path(path).is_file()):
            save_json(sanitize(self.cassette, self.patterns), path)


_active: ContextVar[_Recording | None] = ContextVar("evaltrace", default=None)


@contextmanager
def record(
    path: str | Path,
    metadata: CassetteMetadata | dict[str, Any] | None = None,
    *,
    policy: Policy | None = None,
) -> Iterator[Cassette]:
    """Save on exit. Failed sessions only write a new cassette, preserving prior files.

    Child tasks and explicitly copied contexts share this session. Join all
    workers before leaving the block. Calls still in progress at exit are
    omitted and later calls in inherited contexts run without recording.
    """
    patterns = (policy or project_policy()).patterns
    safe = Redactor(patterns)
    info = CassetteMetadata.model_validate({} if metadata is None else metadata)
    cassette = Cassette(
        metadata=info.model_copy(
            update={
                "model": safe.text(info.model),
                "prompt_hash": safe.text(info.prompt_hash),
            }
        )
    )
    session = _Recording(cassette, patterns, fingerprint_key())
    with bind_session(_active, session):
        try:
            yield cassette
        except BaseException as exc:
            try:
                session.finish(path, failed=True)
            except Exception:
                exc.add_note("Could not save cassette.")
            raise
        else:
            session.finish(path)


def _snapshot_args(
    func: Callable[..., Any],
    args: tuple[Any, ...],
    kwargs: dict[str, Any],
    patterns: _Patterns,
    key: bytes | None,
) -> tuple[dict[str, JsonValue], str | None]:
    try:
        arguments = inspect.signature(func).bind(*args, **kwargs).arguments
    except (TypeError, ValueError):
        # Let the original function handle invalid calls.
        arguments = {"args": args, "kwargs": kwargs}
    else:
        # Exclude only an actual method receiver, never a plain tool input named self.
        if args and arguments and not inspect.ismethod(func):
            owner = args[0] if isinstance(args[0], type) else type(args[0])
            descriptor = inspect.getattr_static(
                owner, getattr(func, "__name__", ""), None
            )
            if isinstance(descriptor, classmethod):
                descriptor = descriptor.__func__
            if (
                inspect.isfunction(descriptor)
                and getattr(descriptor, "__wrapped__", None) is func
                and next(iter(arguments.values())) is args[0]
            ):
                arguments.pop(next(iter(arguments)))
    snapshot, digest = snapshot_arguments(arguments, patterns, key)
    return (snapshot if isinstance(snapshot, dict) else {"args": snapshot}), digest


def _snapshot_metadata(
    metadata: _Metadata | None,
    args: tuple[Any, ...],
    kwargs: dict[str, Any],
    patterns: _Patterns,
) -> dict[str, JsonValue]:
    if metadata is None:
        return {}
    try:
        if callable(metadata):
            try:
                inspect.signature(metadata).bind(*args, **kwargs)
            except TypeError:
                metadata = metadata()
            else:
                metadata = metadata(*args, **kwargs)
        snapshot = redact(dict(metadata), patterns=patterns)
        return snapshot if isinstance(snapshot, dict) else {}
    except Exception:
        # Optional instrumentation must not alter a tool's return or exception.
        return {}


@contextmanager
def _outer_call() -> Iterator[None]:
    # Replay skips the entire tool body, including calls to other traced tools.
    # A separately entered record() inside the body still gets its own session.
    token = _active.set(None)
    try:
        yield
    finally:
        _active.reset(token)


@contextmanager
def _capture(
    session: _Recording,
    name: str,
    metadata: _Metadata | None,
    func: Callable[..., Any],
    args: tuple[Any, ...],
    kwargs: dict[str, Any],
) -> Iterator[Callable[[Any], None]]:
    safe = Redactor(session.patterns)
    info = _snapshot_metadata(metadata, args, kwargs, session.patterns)
    snapshot, digest = _snapshot_args(func, args, kwargs, session.patterns, session.key)
    safe_name = safe.text(name)
    safe_args = safe.clean(snapshot)
    # Copied contexts share the same list. Reserve the ID and position together,
    # then let each tool finish its own event without holding a lock across I/O.
    with session.lock:
        events = session.cassette.events
        event = ToolCallEvent(
            id=str(len(events) + 1),
            tool_name=safe_name,
            metadata=info,
            args=safe_args,
            args_fingerprint=digest,
        )
        if not session.closed:
            session.pending.add(event.id)
            events.append(event)

    def complete(result: Any) -> None:
        # Keep snapshotting inside the pending interval, outside tool latency.
        event.latency_ms = (perf_counter_ns() - start) / 1_000_000
        event.result = redact(result, patterns=session.patterns)

    start = perf_counter_ns()
    try:
        yield complete
    except BaseException as exc:
        event.latency_ms = (perf_counter_ns() - start) / 1_000_000
        try:
            message = str(exc)
            if len(exc.args) == 1 and isinstance(exc.args[0], (dict, list)):
                message = str(redact(exc.args[0], patterns=session.patterns))
            event.error = safe.text(f"{type(exc).__name__}: {message}")
        except Exception:
            event.error = type(exc).__name__
        raise
    finally:
        with session.lock:
            session.pending.discard(event.id)


@overload
def trace(
    func: Callable[_P, _R],
    *,
    name: str | None = None,
    metadata: _Metadata | None = None,
) -> Callable[_P, _R]: ...


@overload
def trace(
    func: None = None, *, name: str | None = None, metadata: _Metadata | None = None
) -> Callable[[Callable[_P, _R]], Callable[_P, _R]]: ...


def trace(
    func: Callable[_P, _R] | None = None,
    *,
    name: str | None = None,
    metadata: _Metadata | None = None,
) -> Callable[_P, _R] | Callable[[Callable[_P, _R]], Callable[_P, _R]]:
    """Trace a tool, optionally naming it and attaching recording-only metadata.

    Metadata may be a mapping, a zero-argument provider, or a provider taking
    the tool's arguments. Provider failures leave the event without metadata.
    """
    if name is not None and (not isinstance(name, str) or not name.strip()):
        raise ValueError("A trace name must be a nonempty string")
    if func is None:
        return lambda tool: trace(tool, name=name, metadata=metadata)
    if isinstance(func, (classmethod, staticmethod)):
        return type(func)(trace(func.__func__, name=name, metadata=metadata))
    if not callable(func):
        raise TypeError("Expected a callable tool")
    tool_name = name or getattr(func, "__name__", type(func).__name__)
    if inspect.iscoroutinefunction(func) or inspect.iscoroutinefunction(
        getattr(func, "__call__", None)
    ):

        @wraps(func)
        async def async_wrapper(*args: _P.args, **kwargs: _P.kwargs) -> Any:
            player = _active_replay.get()
            if player is not None:
                return cast(
                    _R,
                    player.call(
                        tool_name,
                        *_snapshot_args(
                            func, args, kwargs, player.patterns, player.key
                        ),
                    ),
                )
            session = _active.get()
            if session is None or session.closed:
                return await func(*args, **kwargs)
            with (
                _outer_call(),
                _capture(session, tool_name, metadata, func, args, kwargs) as complete,
            ):
                result = await func(*args, **kwargs)
                complete(result)
            return result

        async_wrapper.__evaltrace_metadata__ = metadata
        return cast(Callable[_P, _R], async_wrapper)

    @wraps(func)
    def wrapper(*args: _P.args, **kwargs: _P.kwargs) -> _R:
        player = _active_replay.get()
        if player is not None:
            return cast(
                _R,
                player.call(
                    tool_name,
                    *_snapshot_args(func, args, kwargs, player.patterns, player.key),
                ),
            )
        session = _active.get()
        if session is None or session.closed:
            return func(*args, **kwargs)
        with (
            _outer_call(),
            _capture(session, tool_name, metadata, func, args, kwargs) as complete,
        ):
            result = func(*args, **kwargs)
            complete(result)
        return result

    wrapper.__evaltrace_metadata__ = metadata
    return wrapper


def wrap_tools(tools: dict[str, Callable[..., Any]]) -> dict[str, Callable[..., Any]]:
    """Return a new registry using each registry key as the recorded tool name."""
    result = {}
    for name, tool in tools.items():
        # Reuse the original callable so a decorated registry entry emits one event.
        if hasattr(tool, "__evaltrace_metadata__"):
            wrapper = trace(
                tool.__wrapped__, name=name, metadata=tool.__evaltrace_metadata__
            )
            if inspect.ismethod(tool):
                wrapper = wrapper.__get__(tool.__self__)
            result[name] = wrapper
        else:
            result[name] = trace(tool, name=name)
    return result
