"""Convert tool logs and combine traces without executing tools."""

import json
import re
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from hashlib import sha256
from math import isfinite
from typing import Any
from pathlib import Path

from .policy import project_policy
from .privacy import sanitize
from .schema import Cassette, CassetteMetadata, ToolCallEvent, sum_costs

_EPOCH = datetime(1970, 1, 1, tzinfo=UTC)


class JsonlError(ValueError):
    """A malformed log entry, reported without exposing the payload."""


def import_jsonl(path: str | Path) -> Cassette:
    """Read one call per line. Both latency and latency_ms are milliseconds."""
    events: list[ToolCallEvent] = []
    metadata = None
    with Path(path).open("rb") as stream:
        for number, line in enumerate(stream, 1):
            if not line.strip():
                continue
            try:
                row = json.loads(line)
                if not isinstance(row, dict):
                    raise ValueError
                if "_evaltrace" in row:
                    if events or metadata is not None:
                        raise ValueError
                    metadata = CassetteMetadata.model_validate_json(
                        json.dumps(row.pop("_evaltrace"), allow_nan=False)
                    )
                    if not row:
                        continue
                if "latency" in row:
                    if "latency_ms" in row and row["latency"] != row["latency_ms"]:
                        raise ValueError
                    row["latency_ms"] = row.pop("latency")
                row.setdefault("id", str(len(events) + 1))
                row.setdefault("args", {})
                row.setdefault(
                    "timestamp",
                    (metadata.timestamp if metadata else _EPOCH).isoformat(),
                )
                events.append(
                    ToolCallEvent.model_validate_json(json.dumps(row, allow_nan=False))
                )
            except ValueError as exc:
                raise JsonlError(f"Invalid JSONL record on line {number}") from exc
    if metadata is None:
        metadata = CassetteMetadata(timestamp=events[0].timestamp if events else _EPOCH)
    return Cassette(metadata=metadata, events=events)


def export_jsonl(cassette: Cassette, path: str | Path | None = None) -> str:
    """Return JSONL and optionally write it. Keep run metadata on the first line."""
    first = cassette.events[0].model_dump(mode="json") if cassette.events else {}
    first["_evaltrace"] = cassette.metadata.model_dump(mode="json")
    lines = [json.dumps(first, ensure_ascii=False, separators=(",", ":"))]
    lines.extend(event.model_dump_json() for event in cassette.events[1:])
    content = "\n".join(lines) + "\n"
    if path is not None:
        destination = Path(path)
        destination.parent.mkdir(parents=True, exist_ok=True)
        destination.write_text(content, encoding="utf-8")
    return content


def export_mermaid(cassette: Cassette) -> str:
    """Render a sequence diagram without including arguments or response data."""
    lines = ["sequenceDiagram", "    participant Agent"]
    tools: dict[str, str] = {}
    for event in cassette.events:
        if event.tool_name not in tools:
            alias = f"Tool{len(tools) + 1}"
            tools[event.tool_name] = alias
            # Keep user-supplied labels out of Mermaid's statement syntax.
            label = re.sub(
                r"[^\w .-]",
                lambda match: f"#{ord(match[0])};",
                " ".join(event.tool_name.split()),
            )
            lines.append(f"    participant {alias} as {label or alias}")
    for event in cassette.events:
        alias = tools[event.tool_name]
        status = "error" if event.error is not None else "ok"
        lines.append(f"    Agent->>{alias}: call")
        lines.append(f"    {alias}-->>Agent: {status} ({event.latency_ms:.2f} ms)")
    return "\n".join(lines) + "\n"


def _merge_metadata(runs: list[CassetteMetadata]) -> CassetteMetadata:
    first = runs[0]
    return CassetteMetadata(
        model=first.model if all(run.model == first.model for run in runs) else "mixed",
        prompt_hash=first.prompt_hash
        if all(run.prompt_hash == first.prompt_hash for run in runs)
        else "",
        timestamp=first.timestamp,
        total_tokens=sum(run.total_tokens for run in runs),
        total_cost_usd=sum_costs(run.total_cost_usd for run in runs),
    )


def merge_cassettes(cassettes: list[Cassette]) -> Cassette:
    """Concatenate in caller order and assign fresh sequential event IDs."""
    if not cassettes:
        raise ValueError("Expected at least one cassette")
    runs = [cassette.metadata for cassette in cassettes]
    metadata = _merge_metadata(runs)
    calls = (event for cassette in cassettes for event in cassette.events)
    events = [
        event.model_copy(update={"id": str(index)})
        for index, event in enumerate(calls, 1)
    ]
    return Cassette(metadata=metadata, events=events)


# OTLP JSON uses typed AnyValue objects. Flat exporters also emit plain values.
def _any_value(value: Any) -> Any:
    if not isinstance(value, dict) or len(value) != 1:
        return value
    kind, item = next(iter(value.items()))
    if kind == "intValue":
        return int(item)
    if kind in ("stringValue", "doubleValue", "boolValue", "bytesValue"):
        return item
    if kind == "arrayValue":
        return [_any_value(v) for v in item.get("values", [])]
    if kind == "kvlistValue":
        return _attributes(item.get("values", []))
    return value


def _attributes(raw: Any) -> dict[str, Any]:
    if isinstance(raw, dict):
        return {key: _any_value(value) for key, value in raw.items()}
    if not isinstance(raw, list):
        raise ValueError
    return {entry["key"]: _any_value(entry["value"]) for entry in raw}


def _first(attrs: dict[str, Any], *keys: str, default: Any = None) -> Any:
    return next((attrs[key] for key in keys if key in attrs), default)


def _payload(value: Any) -> Any:
    if isinstance(value, str):
        try:
            return json.loads(value)
        except json.JSONDecodeError:
            return value
    return value


def _resources(data: Any) -> Iterator[tuple[dict[str, Any], list[Any]]]:
    if isinstance(data, list):
        data = {"spans": data}
    if not isinstance(data, dict):
        raise ValueError
    if "spans" in data:
        yield {}, [data]
    else:
        if not isinstance(data["resourceSpans"], list):
            raise ValueError
        for resource in data["resourceSpans"]:
            if not isinstance(resource["scopeSpans"], list):
                raise ValueError
            yield (
                _attributes(resource.get("resource", {}).get("attributes", [])),
                resource["scopeSpans"],
            )


def _usage(attrs: dict[str, Any]) -> dict[str, Any]:
    tokens = _first(
        attrs,
        "gen_ai.usage.total_tokens",
        "llm.token_count.total",
        "usage.total_tokens",
        "tool.tokens",
        "total_tokens",
        "tokens",
    )
    if tokens is None:
        inputs = _first(
            attrs,
            "gen_ai.usage.input_tokens",
            "gen_ai.usage.prompt_tokens",
            "input_tokens",
        )
        outputs = _first(
            attrs,
            "gen_ai.usage.output_tokens",
            "gen_ai.usage.completion_tokens",
            "output_tokens",
        )
        if inputs is not None or outputs is not None:
            tokens = int(inputs or 0) + int(outputs or 0)
    cost = _first(
        attrs,
        "gen_ai.usage.cost_usd",
        "gen_ai.usage.total_cost_usd",
        "gen_ai.cost.usd",
        "gen_ai.usage.cost",
        "tool.cost_usd",
        "gen_ai.cost_usd",
        "llm.cost.total",
        "cost_usd",
        "total_cost_usd",
    )
    usage = {}
    if tokens is not None:
        usage["total_tokens"] = int(tokens)
    if cost is not None:
        usage["cost_usd"] = float(cost)
    if any(n < 0 or not isfinite(n) for n in usage.values()):
        raise ValueError
    return usage


def _tool_event(span: dict[str, Any], number: int) -> ToolCallEvent | None:
    attrs = _attributes(span.get("attributes", []))
    name = _first(
        attrs,
        "gen_ai.tool.name",
        "tool.name",
        "tool_name",
        default=span.get("tool_name"),
    )
    args = _first(
        attrs,
        "gen_ai.tool.call.arguments",
        "gen_ai.tool.arguments",
        "gen_ai.tool.call.args",
        "tool.call.arguments",
        "tool.arguments",
        "tool.args",
        "tool.input",
        "args",
        "arguments",
        default=span.get("args"),
    )
    if not name:
        label = span.get("name", "")
        if not (
            args is not None
            or "tool.result" in attrs
            or attrs.get("gen_ai.operation.name") == "execute_tool"
            or attrs.get("openinference.span.kind") == "TOOL"
            or label.startswith(("execute_tool ", "tool.", "tool:"))
        ):
            return None
        name = re.sub(r"^(?:execute_tool |tool[.:] *)", "", label)
    if not name:
        raise ValueError
    if args is None:
        args = attrs.get("input.value", {})
    result = _first(
        attrs,
        "gen_ai.tool.call.result",
        "gen_ai.tool.result",
        "tool.call.result",
        "tool.result",
        "tool.output",
        "output.value",
        "result",
        default=span.get("result"),
    )
    start = int(span.get("startTimeUnixNano", 0))
    end = int(span.get("endTimeUnixNano", start))
    if not 0 <= start <= end < 2**64:
        raise ValueError
    status = span.get("status", {})
    code = str(status.get("code", 0)).removeprefix("STATUS_CODE_")
    error = _first(
        attrs,
        "error.message",
        "exception.message",
        "tool.error",
        "error",
        default=span.get("error"),
    )
    if code in ("2", "ERROR") or error is True:
        error = status.get("message", error)
        if not isinstance(error, str):
            error = next(
                (
                    _attributes(e.get("attributes", [])).get("exception.message")
                    for e in span.get("events", [])
                    if e.get("name") == "exception"
                ),
                None,
            )
            error = error or attrs.get("error.type") or "Tool call failed"
    elif error is False:
        error = None
    metadata = _payload(attrs.get("evaltrace.event.metadata", {}))
    metadata.update(_usage(attrs))
    if start % 1000:
        metadata["otel.start_ns_remainder"] = start % 1000
    if code in ("0", "UNSET") and error is None:
        metadata["otel.status_code"] = 0
    return ToolCallEvent(
        id=str(
            _first(
                attrs,
                "evaltrace.event.id",
                "gen_ai.tool.call.id",
                default=span.get("spanId", number),
            )
        ),
        timestamp=_EPOCH + timedelta(microseconds=start // 1000),
        latency_ms=(end - start) / 1_000_000,
        tool_name=name,
        args=_payload(args),
        result=_payload(result),
        error=error,
        metadata=metadata,
    )


def import_otel(path: str | Path) -> Cassette:
    """Read OTLP resource spans or flat tool spans in input order, masking before return."""
    data = Path(path).read_bytes()
    try:
        runs: list[CassetteMetadata] = []
        events: list[ToolCallEvent] = []
        for resource, scopes in _resources(json.loads(data)):
            offset = len(events)
            for scope in scopes:
                if not isinstance(scope["spans"], list):
                    raise ValueError
                for span in scope["spans"]:
                    event = _tool_event(span, len(events) + 1)
                    if event is not None:
                        events.append(event)
            if "evaltrace.metadata" in resource:
                metadata = CassetteMetadata.model_validate_json(
                    resource["evaltrace.metadata"]
                )
            elif offset < len(events):
                calls = events[offset:]
                metadata = CassetteMetadata(
                    timestamp=calls[0].timestamp,
                    total_tokens=sum(e.metadata.get("total_tokens", 0) for e in calls),
                    total_cost_usd=sum_costs(
                        e.metadata.get("cost_usd", 0) for e in calls
                    ),
                )
            else:
                continue
            runs.append(metadata)
        metadata = _merge_metadata(runs) if runs else CassetteMetadata(timestamp=_EPOCH)
        cassette = Cassette(metadata=metadata, events=events)
        return sanitize(cassette, project_policy().patterns)
    except (
        ValueError,
        KeyError,
        TypeError,
        AttributeError,
        OverflowError,
        RecursionError,
    ):
        raise ValueError("Invalid OpenTelemetry trace or policy") from None


def _attr(key: str, value: str) -> dict[str, Any]:
    return {"key": key, "value": {"stringValue": value}}


def export_otel(cassette: Cassette) -> dict[str, Any]:
    """Build an OTLP JSON trace with deterministic IDs and sanitized payloads."""
    safe = sanitize(cassette, project_policy().patterns)
    run = safe.metadata.model_dump_json()
    identity = sha256(run.encode())
    spans = []
    for index, event in enumerate(safe.events, 1):
        timestamp = event.timestamp
        if timestamp.tzinfo is None:
            timestamp = timestamp.replace(tzinfo=UTC)
        delta = timestamp - _EPOCH
        start = (delta.days * 86400 + delta.seconds) * 10**9 + delta.microseconds * 1000
        remainder = event.metadata.get("otel.start_ns_remainder")
        if type(remainder) is int and 0 <= remainder < 1000:
            start += remainder
        if event.latency_ms > 2**64 / 1_000_000:
            raise ValueError("Duration outside the OTLP range")
        end = start + round(event.latency_ms * 1_000_000)
        if not 0 <= start <= end < 2**64:
            raise ValueError("Timestamp outside the OTLP range")
        status = {"code": 0 if event.metadata.get("otel.status_code") == 0 else 1}
        if event.error is not None:
            status = {"code": 2, "message": event.error}
        attrs = [
            _attr("gen_ai.operation.name", "execute_tool"),
            _attr("gen_ai.tool.name", event.tool_name),
            _attr(
                "gen_ai.tool.call.arguments", json.dumps(event.args, allow_nan=False)
            ),
            _attr("gen_ai.tool.call.result", json.dumps(event.result, allow_nan=False)),
            _attr("evaltrace.event.id", event.id),
        ]
        if event.metadata:
            tokens = event.metadata.get("total_tokens")
            cost = event.metadata.get("cost_usd")
            if type(tokens) is int and 0 <= tokens < 2**63:
                attrs.append(
                    {
                        "key": "gen_ai.usage.total_tokens",
                        "value": {"intValue": str(tokens)},
                    }
                )
            if type(cost) in (float, int) and cost >= 0:
                attrs.append(
                    {
                        "key": "gen_ai.usage.cost_usd",
                        "value": {"doubleValue": float(cost)},
                    }
                )
            attrs.append(
                _attr(
                    "evaltrace.event.metadata",
                    json.dumps(event.metadata, allow_nan=False),
                )
            )
        spans.append(
            {
                "spanId": f"{index:016x}",
                "name": f"execute_tool {event.tool_name}",
                "kind": 1,
                "startTimeUnixNano": str(start),
                "endTimeUnixNano": str(end),
                "attributes": attrs,
                "status": status,
            }
        )
        identity.update(json.dumps(spans[-1], sort_keys=True).encode())
    trace_id = identity.hexdigest()[:32]
    for span in spans:
        span["traceId"] = trace_id
    return {
        "resourceSpans": [
            {
                "resource": {
                    "attributes": [
                        _attr("service.name", "evaltrace"),
                        _attr("evaltrace.metadata", run),
                    ]
                },
                "scopeSpans": [{"scope": {"name": "evaltrace"}, "spans": spans}],
            }
        ]
    }
