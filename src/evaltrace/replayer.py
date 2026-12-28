"""Deterministic playback of recorded tool calls."""

import ast
import hmac
import json
from collections import Counter, deque
from collections.abc import Iterable, Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from pathlib import Path
from random import Random
from threading import Lock
from typing import Any, Literal

from pydantic import JsonValue

from .policy import FaultRule, Policy, filter_args, project_policy
from .privacy import Redactor, fingerprint_key
from .schema import Cassette, load_json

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


def _hide_call_details(cassette: Cassette | None, key: bytes | None) -> bool:
    # Decide once, before consuming any events. Unexpected calls or imported
    # legacy rows can repeat key material under names the redactor cannot infer.
    return key is not None or (
        cassette is not None
        and any(event.args_fingerprint is not None for event in cassette.events)
    )


def verify_fingerprint(
    expected: str | None, actual: str | None, key: bytes | None, safe: Redactor
) -> None:
    """Verify a matched event before consumption in strict, fuzzy and MCP replay."""
    if expected is None:
        return  # Legacy or unmasked event.
    if not key or not key.strip():
        message = (
            "A fingerprint key is required to verify this fingerprinted cassette. "
            "Set EVALTRACE_FINGERPRINT_KEY for replay, including fuzzy mode."
        )
    elif actual is None or not hmac.compare_digest(expected, actual):
        message = (
            "Credential fingerprint mismatch. Check the recording key and masked "
            "arguments, including fields ignored by fuzzy replay."
        )
    else:
        return
    # Never interpolate tool inputs, key material or digests into diagnostics.
    raise CassetteMismatchError(safe.text(message))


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


def _canonical(args: JsonValue) -> str:
    return json.dumps(args, sort_keys=True, allow_nan=False)


def _describe(name: str, args: dict[str, JsonValue], safe: Redactor) -> str:
    return f"tool_name={safe.text(name)!r}, args={json.dumps(safe.clean(args), sort_keys=True)}"


def _recorded_exception(error: str, safe: Redactor) -> Exception:
    # Phase 1 stores only the exception name and text. Never import cassette types.
    name, separator, message = error.partition(": ")
    if not separator or name not in _ERROR_TYPES:
        return RuntimeError(safe.text(error))
    if name == "KeyError" and message.startswith(("'", '"')):
        # KeyError formats a single key with repr, including string quotes.
        try:
            key = ast.literal_eval(message)
        except (SyntaxError, ValueError):
            return RuntimeError(safe.text(error))
        if isinstance(key, str):
            return KeyError(safe.text(key))
    return _ERROR_TYPES[name](safe.text(message))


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
        self.lock = Lock()
        self.rules = rules
        self.calls: Counter[str] = Counter()
        self.random = Random(seed)
        self.key = fingerprint_key()
        self.hide_details = _hide_call_details(cassette, self.key)
        self.patterns = policy.patterns
        self.safe = Redactor(self.patterns)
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
        self.closed = False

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
                or f"Injected {rule.error_type} for tool {self.safe.text(tool_name)!r} at call index {index}"
            )
            raise _FAULT_TYPES[rule.error_type](self.safe.text(message))

    def call(
        self, tool_name: str, args: dict[str, JsonValue], digest: str | None
    ) -> JsonValue:
        filtered = filter_args(args, self.paths, self.ignored)
        # A copied Context shares the cursor, fault counters and seeded RNG.
        # Select and consume one event atomically even for repeated fuzzy calls.
        with self.lock:
            if self.closed:
                # A child with a copied context must never fall back to live I/O.
                raise CassetteMismatchError(self.safe.text("Replay session is closed."))
            return self._consume(tool_name, filtered, digest)

    def _consume(
        self, tool_name: str, filtered: dict[str, JsonValue], digest: str | None
    ) -> JsonValue:
        # Legacy recordings can contain plaintext PII. Only mask the incoming
        # call for comparison with a sanitized recording, never the stored data.
        actual = {_canonical(filtered), _canonical(self.safe.clean(filtered))}
        names = (tool_name, self.safe.text(tool_name))
        for index, event in enumerate(self.remaining):
            if event.tool_name in names and _canonical(event.args) in actual:
                try:
                    verify_fingerprint(
                        event.args_fingerprint, digest, self.key, self.safe
                    )
                except CassetteMismatchError:
                    self.mismatched = True
                    raise
                # Consume even failed calls. Repeated fuzzy matches use recording order.
                del self.remaining[index]
                if self.rules:
                    self._inject(tool_name)
                if event.error is not None:
                    raise _recorded_exception(event.error, self.safe)
                return event.result
            if not self.fuzzy:
                break

        self.mismatched = True
        if self.hide_details:
            message = (
                "Tool or argument mismatch during replay."
                if self.remaining
                else "Unexpected tool call after end of cassette."
            )
            raise CassetteMismatchError(self.safe.text(message))
        expected = "<end of cassette>"
        if self.remaining:
            candidate = self.remaining[0]
            if self.fuzzy:
                candidate = next(
                    (e for e in self.remaining if e.tool_name == tool_name), candidate
                )
            expected = _describe(candidate.tool_name, candidate.args, self.safe)
        raise CassetteMismatchError(
            f"Expected {expected}\nActual {_describe(tool_name, filtered, self.safe)}"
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

    Both modes require the original EVALTRACE_FINGERPRINT_KEY for each
    fingerprinted event. Fuzzy replay allows reordering and changes to ignored
    non-secret fields. It selects the first remaining match in recording order
    and verifies the digest of masked values computed before filtering.
    A failed check leaves that event pending and never tries another candidate.
    Events without fingerprints retain sanitized matching in both modes.
    Join child tasks before exit. Late calls in copied contexts fail closed.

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
    completed = False
    try:
        yield
        completed = True
    finally:
        _active_replay.reset(token)
        with player.lock:
            player.closed = True
            # Avoid reporting a second failure if the caller handled a mismatch.
            if completed and player.remaining and not player.mismatched:
                if player.hide_details:
                    raise CassetteMismatchError(
                        player.safe.text(
                            "Expected another tool call before end of replay."
                        )
                    )
                event = player.remaining[0]
                raise CassetteMismatchError(
                    f"Expected {_describe(event.tool_name, event.args, player.safe)}\nActual <end of replay>"
                )
