"""Shared sensitive-data checks for inspecting and sanitizing saved cassettes."""

import re
from collections.abc import Iterator

from pydantic import JsonValue

from .recorder import _MASK, _private_key, _scrub_text
from .schema import Cassette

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
    "phone": re.compile(
        r"(?<!\w)(?:\+?1[ .-]?)?(?:\(\d{3}\)|\d{3})[ .-]?\d{3}[ .-]?\d{4}\b"
    ),
}


def scan(
    value: JsonValue, patterns: tuple[re.Pattern[str], ...], path: str = "$"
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
            if _CREDENTIAL_FIELD.search(key) and item not in (None, "", "[REDACTED]"):
                yield "secret", field
            else:
                yield from scan(item, patterns, field)
    elif isinstance(value, list):
        for index, item in enumerate(value):
            yield from scan(item, patterns, f"{path}[{index}]")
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
    r"^(?:e[-_]?mail|phone(?:_number)?|ssn|social_security_number)$", re.I
)


def sanitize(cassette: Cassette, patterns: tuple[re.Pattern[str], ...]) -> Cassette:
    """Redact payloads and free text while preserving schema keys and measurements."""

    def text(value: str) -> str:
        value = _PEM.sub(_MASK, value)
        value = _scrub_text(value, ())
        for pattern in (_CREDENTIAL, *_PII.values(), *patterns):
            value = pattern.sub(_MASK, value)
        return value

    def clean(value: JsonValue) -> JsonValue:
        if isinstance(value, str):
            return text(value)
        if isinstance(value, list):
            return [clean(item) for item in value]
        if isinstance(value, dict):
            result: dict[str, JsonValue] = {}
            for key, item in value.items():
                safe = text(key)
                if safe in result:
                    raise ValueError("Redaction would merge distinct JSON keys")
                sensitive = (
                    _private_key.search(key)
                    or _CREDENTIAL_FIELD.search(key)
                    or _PII_FIELD.search(key)
                )
                result[safe] = _MASK if sensitive and item is not None else clean(item)
            return result
        return value

    data = cassette.model_dump()
    for field in ("model", "prompt_hash"):
        data["metadata"][field] = text(data["metadata"][field])
    for event in data["events"]:
        for field in ("id", "tool_name", "args", "result", "error"):
            event[field] = clean(event[field])
    return Cassette.model_validate(data)
