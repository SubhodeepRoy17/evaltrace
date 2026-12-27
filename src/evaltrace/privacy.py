"""Shared sensitive-data checks for inspecting and sanitizing saved cassettes."""

import hmac
import json
import math
import os
import re
from collections.abc import Iterator
from typing import Any, Self

from pydantic import (
    BaseModel,
    ConfigDict,
    JsonValue,
    PrivateAttr,
    SecretBytes,
    SecretStr,
    SerializerFunctionWrapHandler,
    model_serializer,
)

from .policy import Policy, project_policy
from .schema import Cassette, ToolCallEvent

_Patterns = tuple[re.Pattern[str], ...]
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


def fingerprint_key() -> bytes | None:
    """Read once per session. An unset or empty key disables fingerprinting."""
    key = os.environ.get("EVALTRACE_FINGERPRINT_KEY")
    return key.encode() if key else None


def _scrub(
    value: Any,
    patterns: _Patterns,
    masked: list[str] | None = None,
    path: tuple[str | int, ...] = (),
) -> JsonValue:
    if isinstance(value, BaseModel):
        value = value.model_dump(mode="json")
    if isinstance(value, dict):
        if not all(isinstance(key, str) for key in value):
            return "[UNSERIALIZABLE]"
        result = {}
        for key, item in value.items():
            safe_key = _scrub_text(key, patterns)
            if masked is not None and key != safe_key:
                masked.append(json.dumps([path, "key", key]))
            if _private_key.search(key):
                if masked is not None:
                    masked.append(
                        json.dumps(
                            [(*path, key), "field", item],
                            sort_keys=True,
                            default=_json_secret,
                        )
                    )
                result[safe_key] = _MASK
            else:
                result[safe_key] = _scrub(item, patterns, masked, (*path, key))
        return result
    if isinstance(value, (list, tuple)):
        return [
            _scrub(item, patterns, masked, (*path, i)) for i, item in enumerate(value)
        ]
    if isinstance(value, str):
        safe = _scrub_text(value, patterns)
        if masked is not None and safe != value:
            masked.append(json.dumps([path, "text", value]))
        return safe
    if value is None or isinstance(value, int):
        return value
    if isinstance(value, float) and math.isfinite(value):
        return value
    # Never consume a tool's iterator or call repr on opaque objects.
    return "[UNSERIALIZABLE]"


def _json_secret(value: Any) -> Any:
    # Only the transient HMAC input can unwrap a masked credential.
    if isinstance(value, (SecretStr, SecretBytes)):
        return value.get_secret_value()
    if isinstance(value, BaseModel):
        return value.model_dump(mode="json")
    if isinstance(value, bytes):
        return {"bytes": value.hex()}
    return "[UNSERIALIZABLE]"


def snapshot_arguments(
    arguments: Any, patterns: _Patterns, key: bytes | None
) -> tuple[JsonValue, str | None]:
    """Keep only the sanitized snapshot and one digest of path-bound masked values."""
    if key is None:
        return redact(arguments, patterns=patterns), None
    masked: list[str] = []
    try:
        snapshot = _scrub(arguments, patterns, masked)
    except Exception:
        # Match the recorder's fallback for non-JSON objects and cycles.
        return redact(arguments, patterns=patterns), None
    if not masked:
        return snapshot, None
    # JSON escapes embedded newlines; sorting makes dict insertion order irrelevant.
    data = "\n".join(sorted(masked)).encode()
    return snapshot, hmac.digest(key, data, "sha256").hex()


def fingerprint_matches(
    expected: str | None, actual: str | None, key: bytes | None
) -> bool:
    # Legacy recordings have no fingerprint. Never silently accept a missing
    # actual digest when verification is enabled and the recording has one.
    if key is None or expected is None:
        return True
    return actual is not None and hmac.compare_digest(expected, actual)


def redact(value: Any, *, patterns: _Patterns | None = None) -> JsonValue:
    """Make a detached JSON snapshot, masking common credentials."""
    if patterns is None:
        patterns = project_policy().patterns
    try:
        return _scrub(value, patterns)
    except Exception:
        # Recursive objects and custom serializers must not break tool execution.
        return "[UNSERIALIZABLE]"


_CREDENTIAL_FIELD = re.compile(
    r"(?:^|[_-])(?:api[_-]?key|(?:access|refresh|auth|id)?[_-]?token|"
    r"authorization|password|(?:client[_-]?)?secret|private[_-]?key)$",
    re.I,
)
_CREDENTIAL = re.compile(
    r"\b(?:sk-[\w-]+|gh[pousr]_[\w]+|github_pat_[\w]+|AKIA[A-Z0-9]{16}|"
    r"eyJ[\w-]+\.[\w-]+\.[\w-]+|Bearer\s+[\w.~+/=-]+)|"
    r"-----BEGIN (?:[A-Z]+ )?PRIVATE KEY-----|"
    r"""\b(?:api[_-]?key|(?:access|refresh|auth)?[_-]?token|password|secret)["']?\s*[:=]\s*["']?[\w.+/=-]+""",
    re.I,
)
_PII = {
    "email": re.compile(r"\b[\w.%+-]+@[\w.-]+\.[a-zA-Z]{2,}\b"),
    "SSN": re.compile(r"\b\d{3}-\d{2}-\d{4}\b"),
    # Bare digit strings also represent epochs and IDs. Require phone
    # formatting in free text, or an explicit country code for compact numbers.
    "phone": re.compile(
        r"(?<!\w)(?:\+1 ?\d{10}|(?:\+?1[ .-]?)?"
        r"(?:\(\d{3}\)[ .-]?\d{3}[ .-]?|\d{3}([ .-])\d{3}\1)\d{4})\b"
    ),
}


_PHONE_FIELD = re.compile(r"^phone(?:_?number)?$", re.I)
_SCHEMA_VALUES = frozenset({"default", "examples", "example", "const", "enum"})


def scan(
    value: JsonValue,
    patterns: tuple[re.Pattern[str], ...],
    path: str = "$",
    *,
    tool_list: bool = False,
    properties: bool = False,
) -> Iterator[tuple[str, str]]:
    """Use positions for arbitrary JSON keys so diagnostics never expose key text."""
    if isinstance(value, dict):
        for index, (key, item) in enumerate(value.items()):
            field = (
                f"{path}.{key}"
                if path in ("$", "$.metadata")
                or re.fullmatch(r"\$\.events\[\d+\]", path)
                else f"{path}[field {index + 1}]"
            )
            yield from scan(key, patterns, f"{field} (key)")
            definition = properties and isinstance(item, dict)
            if _CREDENTIAL_FIELD.search(key) and item not in (None, "", _MASK):
                if not definition or _SCHEMA_VALUES.intersection(item):
                    yield "secret", field
                    continue
            if _PHONE_FIELD.fullmatch(key) and re.fullmatch(r"1?\d{10}", str(item)):
                yield "phone", field
            discovery = (
                key == "result"
                and path.startswith("$.mcp_interactions[")
                and value.get("method") == "tools/list"
            )
            yield from scan(
                item,
                patterns,
                field,
                tool_list=tool_list or discovery,
                properties=tool_list and key == "properties",
            )
    elif isinstance(value, list):
        for index, item in enumerate(value):
            yield from scan(item, patterns, f"{path}[{index}]", tool_list=tool_list)
    elif isinstance(value, str):
        if _CREDENTIAL.search(value) or any(
            pattern.search(value) for pattern in patterns
        ):
            yield "secret", path
        for kind, pattern in _PII.items():
            if pattern.search(value):
                yield kind, path


_PEM = re.compile(
    r"-----BEGIN ([A-Z ]*PRIVATE KEY)-----.*?(?:-----END \1-----|\Z)", re.S
)
_PII_FIELD = re.compile(
    r"^(?:e[-_]?mail|phone(?:_?number)?|ssn|social_security_number)$", re.I
)


class Redactor:
    """Stronger output filtering, separate from the recorder's stable match keys."""

    def __init__(self, patterns: _Patterns, *, reject_collisions: bool = False) -> None:
        self.patterns = patterns
        self.reject_collisions = reject_collisions

    def text(self, value: str) -> str:
        # Proxy cassettes store JSON-RPC errors as strings. Decode before
        # masking so escaped characters and sensitive parent keys survive.
        if value.lstrip().startswith(("{", "[")):
            try:
                payload = json.loads(value)
            except ValueError:
                pass
            else:
                cleaned = self.clean(payload)
                # Keep the original formatting when no fields changed. Running
                # assignment regexes on JSON could strip quotes around a mask.
                if cleaned == payload:
                    return value
                return json.dumps(cleaned, ensure_ascii=False)
        value = _PEM.sub(_MASK, value)
        value = _scrub_text(value, ())
        for pattern in (_CREDENTIAL, *_PII.values(), *self.patterns):
            value = pattern.sub(_MASK, value)
        return value

    def failure(self, message: str) -> str:
        # Apply even anchored custom patterns to names embedded in failure text.
        prefix, _, detail = message.partition(": ")
        if prefix in ("New tool", "Missing tool", "Loop"):
            name, separator, suffix = (
                detail.rpartition(" called ") if prefix == "Loop" else (detail, "", "")
            )
            message = f"{prefix}: {self.text(name)}{separator}{suffix}"
        return self.text(message)

    @staticmethod
    def sensitive(key: str) -> bool:
        return bool(
            _private_key.search(key)
            or _CREDENTIAL_FIELD.search(key)
            or _PII_FIELD.search(key)
        )

    def discovery_result(self, method: str, value: JsonValue) -> JsonValue:
        return self.clean(value, tool_list=method == "tools/list")

    def clean(
        self, value: JsonValue, *, tool_list: bool = False, properties: bool = False
    ) -> JsonValue:
        if isinstance(value, str):
            return self.text(value)
        if isinstance(value, list):
            return [self.clean(item, tool_list=tool_list) for item in value]
        if isinstance(value, dict):
            result: dict[str, JsonValue] = {}
            for key, item in value.items():
                safe = self.text(key)
                if safe in result:
                    if self.reject_collisions:
                        raise ValueError("Redaction would merge distinct JSON keys")
                    # A preview can omit ambiguous values, never overwrite with raw data.
                    result[safe] = _MASK
                    continue
                if self.sensitive(key) and item is not None:
                    if properties and isinstance(item, dict):
                        # JSON Schema property names describe inputs, not credentials.
                        # Omit literal values supplied for sensitive fields.
                        item = {
                            k: v for k, v in item.items() if k not in _SCHEMA_VALUES
                        }
                    else:
                        result[safe] = _MASK
                        continue
                result[safe] = self.clean(
                    item,
                    tool_list=tool_list,
                    properties=tool_list and key == "properties",
                )
            return result
        return value

    def event(self, event: ToolCallEvent) -> ToolCallEvent:
        return event.model_copy(
            update={
                field: self.clean(getattr(event, field))
                for field in ("id", "tool_name", "args", "result", "error", "metadata")
            }
        )


def sanitize(cassette: Cassette, patterns: _Patterns) -> Cassette:
    """Redact payloads and free text while preserving schema keys and measurements."""
    safe = Redactor(patterns, reject_collisions=True)
    metadata = cassette.metadata.model_copy(
        update={
            "model": safe.text(cassette.metadata.model),
            "prompt_hash": safe.text(cassette.metadata.prompt_hash),
        }
    )
    return cassette.model_copy(
        update={
            "metadata": metadata,
            "events": [safe.event(event) for event in cassette.events],
            "mcp_interactions": [
                item.model_copy(
                    update={
                        "params": safe.clean(item.params),
                        "result": safe.discovery_result(item.method, item.result),
                        "error": safe.clean(item.error),
                    }
                )
                for item in cassette.mcp_interactions
            ],
        }
    )


class Report(BaseModel):
    """Keep raw values for analysis and use detached copies for presentation."""

    model_config = ConfigDict(strict=True, extra="forbid", allow_inf_nan=False)
    _patterns: _Patterns | None = PrivateAttr(default=None)

    def with_policy(self, policy: Policy | None) -> Self:
        if policy is not None:
            self._patterns = policy.patterns
        return self

    def for_display(self) -> Self:
        safe = Redactor(
            project_policy().patterns if self._patterns is None else self._patterns
        )
        return self.model_copy(update=self._display_fields(safe))

    def _display_fields(self, safe: Redactor) -> dict[str, Any]:
        raise NotImplementedError

    @model_serializer(mode="wrap", when_used="json")
    def _serialize(self, handler: SerializerFunctionWrapHandler) -> dict[str, Any]:
        return handler(self.for_display())
