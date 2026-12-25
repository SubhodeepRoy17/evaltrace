"""Deterministic playback of recorded tool calls."""

import ast
import json
from collections import deque
from collections.abc import Iterable, Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from pathlib import Path
from typing import Literal

from pydantic import JsonValue

from .schema import Cassette, ToolCallEvent, load_json

_DEFAULT_VOLATILE = frozenset({"timestamp", "uuid", "request_id"})
_ERROR_TYPES = {
    cls.__name__: cls
    for cls in (
        Exception,
        ValueError,
        TypeError,
        RuntimeError,
        LookupError,
        KeyError,
        IndexError,
        ArithmeticError,
        ZeroDivisionError,
        OverflowError,
        AttributeError,
        AssertionError,
        NotImplementedError,
        OSError,
        FileNotFoundError,
        PermissionError,
        TimeoutError,
        ConnectionError,
    )
}


class CassetteMismatchError(Exception):
    """A call differs from the cassette, is missing, or is unexpected."""


def _canonical(value: JsonValue, ignored: frozenset[str]) -> str:
    def filtered(item: JsonValue) -> JsonValue:
        if isinstance(item, dict):
            return {k: filtered(v) for k, v in item.items() if k not in ignored}
        if isinstance(item, list):
            return [filtered(v) for v in item]
        return item

    return json.dumps(
        filtered(value) if ignored else value, sort_keys=True, allow_nan=False
    )


def _describe(event: ToolCallEvent) -> str:
    return f"tool_name={event.tool_name!r}, args={_canonical(event.args, frozenset())}"


def _recorded_exception(error: str) -> Exception:
    # Phase 1 stores only the exception name and text. Never import cassette types.
    name, separator, message = error.partition(": ")
    if not separator or name not in _ERROR_TYPES:
        return RuntimeError(error)
    if name == "KeyError" and message.startswith(("'", '"')):
        # KeyError formats a single key with repr, including string quotes.
        try:
            key = ast.literal_eval(message)
        except (SyntaxError, ValueError):
            return RuntimeError(error)
        if isinstance(key, str):
            return KeyError(key)
    return _ERROR_TYPES[name](message)


class _Replayer:
    def __init__(self, cassette: Cassette, fuzzy: bool, ignored: frozenset[str]):
        self.remaining = deque(cassette.events)
        self.fuzzy = fuzzy
        self.ignored = ignored
        self.mismatched = False

    def call(self, tool_name: str, args: dict[str, JsonValue]) -> JsonValue:
        actual = _canonical(args, self.ignored)
        for index, event in enumerate(self.remaining):
            if (
                event.tool_name == tool_name
                and _canonical(event.args, self.ignored) == actual
            ):
                # Consume even failed calls. Repeated fuzzy matches use recording order.
                del self.remaining[index]
                if event.error is not None:
                    raise _recorded_exception(event.error)
                return event.result
            if not self.fuzzy:
                break

        self.mismatched = True
        expected = "<end of cassette>"
        if self.remaining:
            candidate = self.remaining[0]
            if self.fuzzy:
                candidate = next(
                    (e for e in self.remaining if e.tool_name == tool_name), candidate
                )
            expected = _describe(candidate)
        raise CassetteMismatchError(
            f"Expected {expected}\nActual tool_name={tool_name!r}, args={_canonical(args, frozenset())}"
        )


_active_replay: ContextVar[_Replayer | None] = ContextVar(
    "evaltrace_replay", default=None
)


@contextmanager
def replay(
    path: str | Path,
    mode: Literal["strict", "fuzzy"] = "strict",
    *,
    volatile_keys: Iterable[str] = _DEFAULT_VOLATILE,
) -> Iterator[None]:
    """Replay all calls once. Fuzzy mode ignores volatile keys at any depth."""
    if mode not in ("strict", "fuzzy"):
        raise ValueError("mode must be 'strict' or 'fuzzy'")
    ignored = frozenset(volatile_keys) if mode == "fuzzy" else frozenset()
    player = _Replayer(load_json(path), mode == "fuzzy", ignored)
    token = _active_replay.set(player)
    try:
        yield
        # Avoid reporting a second failure if the caller handled a mismatch.
        if player.remaining and not player.mismatched:
            raise CassetteMismatchError(
                f"Expected {_describe(player.remaining[0])}\nActual <end of replay>"
            )
    finally:
        _active_replay.reset(token)
