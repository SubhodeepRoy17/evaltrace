"""Capture tool calls in the current execution context."""

import inspect
import math
import re
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from functools import wraps
from pathlib import Path
from time import perf_counter_ns
from typing import Any, NamedTuple, ParamSpec, TypeVar, cast

from pydantic import BaseModel, JsonValue

from .policy import Policy, project_policy
from .replayer import _active_replay
from .schema import Cassette, CassetteMetadata, ToolCallEvent, save_json

_P = ParamSpec("_P")
_R = TypeVar("_R")
_Patterns = tuple[re.Pattern[str], ...]


class _Recording(NamedTuple):
    cassette: Cassette
    patterns: _Patterns


_active: ContextVar[_Recording | None] = ContextVar("evaltrace", default=None)
_MASK = "[REDACTED]"
_FIELD = r"(?:api[_-]?key|(?:access[_-]?|refresh[_-]?|auth[_-]?)?token|authorization|password|secret)"
_private_key = re.compile(rf"(?:^|[_-]){_FIELD}$", re.I)
_secret = re.compile(r"\bsk-[\w-]+|\bBearer\s+[\w.~+/=-]+", re.I)
_assignment = re.compile(
    rf"""(\b{_FIELD}["']?\s*[:=]\s*)(?:"[^"]*"|'[^']*'|[^\s,;&}}]+)""", re.I
)


def _scrub_text(text: str, patterns: _Patterns) -> str:
    text = _assignment.sub(r"\g<1>" + _MASK, _secret.sub(_MASK, text))
    for pattern in patterns:
        text = pattern.sub(_MASK, text)
    return text


def _scrub(value: Any, patterns: _Patterns) -> JsonValue:
    if isinstance(value, BaseModel):
        value = value.model_dump(mode="json")
    if isinstance(value, dict):
        if not all(isinstance(key, str) for key in value):
            return "[UNSERIALIZABLE]"
        return {
            _scrub_text(key, patterns): _MASK
            if _private_key.search(key)
            else _scrub(item, patterns)
            for key, item in value.items()
        }
    if isinstance(value, (list, tuple)):
        return [_scrub(item, patterns) for item in value]
    if isinstance(value, str):
        return _scrub_text(value, patterns)
    if value is None or isinstance(value, int):
        return value
    if isinstance(value, float) and math.isfinite(value):
        return value
    # Never consume a tool's iterator or call repr on opaque objects.
    return "[UNSERIALIZABLE]"


def redact(value: Any, *, patterns: _Patterns | None = None) -> JsonValue:
    """Make a detached JSON snapshot, masking common credentials."""
    if patterns is None:
        patterns = project_policy().patterns
    try:
        return _scrub(value, patterns)
    except Exception:
        # Recursive objects and custom serializers must not break tool execution.
        return "[UNSERIALIZABLE]"


@contextmanager
def record(
    path: str | Path,
    metadata: CassetteMetadata | dict[str, Any] | None = None,
    *,
    policy: Policy | None = None,
) -> Iterator[Cassette]:
    """Save a cassette on exit, including when a tool exception escapes."""
    patterns = (policy or project_policy()).patterns
    info = CassetteMetadata.model_validate({} if metadata is None else metadata)
    cassette = Cassette(
        metadata=info.model_copy(
            update={
                "model": _scrub_text(info.model, patterns),
                "prompt_hash": _scrub_text(info.prompt_hash, patterns),
            }
        )
    )
    token = _active.set(_Recording(cassette, patterns))
    try:
        yield cassette
    except BaseException as exc:
        try:
            save_json(cassette, path)
        except Exception as write_error:
            exc.add_note(f"Could not save cassette: {write_error}")
        raise
    else:
        save_json(cassette, path)
    finally:
        _active.reset(token)


def _snapshot_args(
    func: Callable[..., Any],
    args: tuple[Any, ...],
    kwargs: dict[str, Any],
    patterns: _Patterns,
) -> dict[str, JsonValue]:
    try:
        arguments = inspect.signature(func).bind(*args, **kwargs).arguments
    except (TypeError, ValueError):
        # Let the original function handle invalid calls.
        arguments = {"args": args, "kwargs": kwargs}
    snapshot = redact(arguments, patterns=patterns)
    return snapshot if isinstance(snapshot, dict) else {"args": snapshot}


@contextmanager
def _capture(
    cassette: Cassette,
    patterns: _Patterns,
    func: Callable[..., Any],
    args: tuple[Any, ...],
    kwargs: dict[str, Any],
) -> Iterator[ToolCallEvent]:
    event = ToolCallEvent(
        id=str(len(cassette.events) + 1),
        tool_name=func.__name__,
        args=_snapshot_args(func, args, kwargs, patterns),
    )
    # Reserve the position before execution so concurrent calls keep invocation order.
    cassette.events.append(event)
    start = perf_counter_ns()
    try:
        yield event
    except BaseException as exc:
        try:
            event.error = _scrub_text(f"{type(exc).__name__}: {exc}", patterns)
        except Exception:
            event.error = type(exc).__name__
        raise
    finally:
        event.latency_ms = (perf_counter_ns() - start) / 1_000_000


def trace(func: Callable[_P, _R]) -> Callable[_P, _R]:
    """Replay, record, or directly execute a sync or async tool."""
    if inspect.iscoroutinefunction(func):

        @wraps(func)
        async def async_wrapper(*args: _P.args, **kwargs: _P.kwargs) -> Any:
            player = _active_replay.get()
            if player is not None:
                return cast(
                    _R,
                    player.call(
                        func.__name__,
                        _snapshot_args(func, args, kwargs, player.patterns),
                    ),
                )
            session = _active.get()
            if session is None:
                return await func(*args, **kwargs)
            with _capture(*session, func, args, kwargs) as event:
                result = await func(*args, **kwargs)
            event.result = redact(result, patterns=session.patterns)
            return result

        return cast(Callable[_P, _R], async_wrapper)

    @wraps(func)
    def wrapper(*args: _P.args, **kwargs: _P.kwargs) -> _R:
        player = _active_replay.get()
        if player is not None:
            return cast(
                _R,
                player.call(
                    func.__name__, _snapshot_args(func, args, kwargs, player.patterns)
                ),
            )
        session = _active.get()
        if session is None:
            return func(*args, **kwargs)
        with _capture(*session, func, args, kwargs) as event:
            result = func(*args, **kwargs)
        event.result = redact(result, patterns=session.patterns)
        return result

    return wrapper
