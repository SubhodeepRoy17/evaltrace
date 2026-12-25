"""Deterministic playback of recorded tool calls."""

import ast
import json
from collections import Counter, deque
from collections.abc import Iterable, Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from pathlib import Path
from random import Random
from typing import Any, Literal

from pydantic import JsonValue

from .policy import FaultRule, Policy, filter_args, project_policy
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


class InjectedFault(Exception):
    """Base class for replay faults, distinct from recorded exceptions."""


class InjectedTimeoutError(TimeoutError, InjectedFault):
    """A simulated timeout without waiting."""


class RateLimitError(RuntimeError, InjectedFault):
    """A simulated rate limit."""


class InjectedRuntimeError(RuntimeError, InjectedFault):
    """A simulated tool failure."""


_FAULT_TYPES = {
    "timeout": InjectedTimeoutError,
    "rate_limit": RateLimitError,
    "runtime_error": InjectedRuntimeError,
}


def _canonical(args: dict[str, JsonValue]) -> str:
    return json.dumps(args, sort_keys=True, allow_nan=False)


def _describe(event: ToolCallEvent) -> str:
    return f"tool_name={event.tool_name!r}, args={_canonical(event.args)}"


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
    def __init__(
        self,
        cassette: Cassette,
        fuzzy: bool,
        ignored: frozenset[str],
        policy: Policy,
        rules: list[FaultRule],
        seed: int,
    ) -> None:
        self.rules = rules
        self.calls: Counter[str] = Counter()
        self.random = Random(seed)
        self.patterns = policy.patterns
        self.paths = policy.ignore_fields if fuzzy else []
        self.remaining = deque(
            event.model_copy(
                update={"args": filter_args(event.args, self.paths, ignored)}
            )
            if fuzzy
            else event
            for event in cassette.events
        )
        self.fuzzy = fuzzy
        self.ignored = ignored
        self.mismatched = False

    def _inject(self, tool_name: str) -> None:
        index = self.calls[tool_name]
        self.calls[tool_name] += 1
        for rule in self.rules:
            if rule.tool_name != tool_name or rule.on_call_index not in (None, index):
                continue
            if rule.probability == 0 or (
                rule.probability < 1 and self.random.random() >= rule.probability
            ):
                continue
            message = (
                rule.message
                or f"Injected {rule.error_type} for tool {tool_name!r} at call index {index}"
            )
            raise _FAULT_TYPES[rule.error_type](message)

    def call(self, tool_name: str, args: dict[str, JsonValue]) -> JsonValue:
        actual = _canonical(filter_args(args, self.paths, self.ignored))
        for index, event in enumerate(self.remaining):
            if event.tool_name == tool_name and _canonical(event.args) == actual:
                # Consume even failed calls. Repeated fuzzy matches use recording order.
                del self.remaining[index]
                if self.rules:
                    self._inject(tool_name)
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
            f"Expected {expected}\nActual tool_name={tool_name!r}, args={actual}"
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
    policy: Policy | None = None,
    fault_rules: Iterable[FaultRule | dict[str, Any]] | None = None,
    seed: int | None = None,
) -> Iterator[None]:
    """Replay all calls once. Fuzzy mode ignores volatile keys at any depth.

    Explicit fault rules replace the policy rules. Pass [] to turn faults off.
    The first triggered rule overrides the recorded outcome after matching.
    """
    if mode not in ("strict", "fuzzy"):
        raise ValueError("mode must be 'strict' or 'fuzzy'")
    ignored = frozenset(volatile_keys) if mode == "fuzzy" else frozenset()
    settings = policy or project_policy()
    rules = (
        settings.fault_rules
        if fault_rules is None
        else [FaultRule.model_validate(rule) for rule in fault_rules]
    )
    player = _Replayer(
        load_json(path),
        mode == "fuzzy",
        ignored,
        settings,
        rules,
        settings.fault_seed if seed is None else seed,
    )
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
