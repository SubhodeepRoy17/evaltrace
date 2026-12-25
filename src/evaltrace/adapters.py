"""Convert tool logs and combine traces without executing tools."""

import json
import re
from datetime import UTC, datetime
from math import fsum
from pathlib import Path

from .schema import Cassette, CassetteMetadata, ToolCallEvent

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


def merge_cassettes(cassettes: list[Cassette]) -> Cassette:
    """Concatenate in caller order and assign fresh sequential event IDs."""
    if not cassettes:
        raise ValueError("Expected at least one cassette")
    runs = [cassette.metadata for cassette in cassettes]
    first = runs[0]
    metadata = CassetteMetadata(
        model=first.model if all(run.model == first.model for run in runs) else "mixed",
        prompt_hash=first.prompt_hash
        if all(run.prompt_hash == first.prompt_hash for run in runs)
        else "",
        timestamp=first.timestamp,
        total_tokens=sum(run.total_tokens for run in runs),
        total_cost_usd=fsum(run.total_cost_usd for run in runs),
    )
    calls = (event for cassette in cassettes for event in cassette.events)
    events = [
        event.model_copy(update={"id": str(index)})
        for index, event in enumerate(calls, 1)
    ]
    return Cassette(metadata=metadata, events=events)
