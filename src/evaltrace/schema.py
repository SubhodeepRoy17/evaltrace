"""Validated cassette format and JSON persistence."""

from collections.abc import Iterable
from datetime import UTC, datetime
from decimal import Decimal
from math import fsum
from pathlib import Path
from tempfile import NamedTemporaryFile
from typing import Any, Literal

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    JsonValue,
    SerializerFunctionWrapHandler,
    model_serializer,
)


def _utc_now() -> datetime:
    return datetime.now(UTC)


class _TraceModel(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid", allow_inf_nan=False)


class ToolCallEvent(_TraceModel):
    id: str
    tool_name: str
    args: dict[str, JsonValue]
    args_fingerprint: str | None = Field(
        default=None, pattern=r"^[0-9a-f]{64}$", repr=False
    )
    result: JsonValue = None
    error: str | None = None
    latency_ms: float = Field(default=0, ge=0)
    timestamp: datetime = Field(default_factory=_utc_now)
    metadata: dict[str, JsonValue] = Field(default_factory=dict)

    @model_serializer(mode="wrap")
    def _serialize(self, handler: SerializerFunctionWrapHandler) -> dict[str, Any]:
        # Keep ordinary events readable by older, strict cassette readers.
        data = handler(self)
        if self.args_fingerprint is None:
            data.pop("args_fingerprint", None)
        if not self.metadata:
            data.pop("metadata", None)
        return data


class CassetteMetadata(_TraceModel):
    model: str = ""
    prompt_hash: str = ""
    timestamp: datetime = Field(default_factory=_utc_now)
    total_tokens: int = Field(default=0, ge=0)
    total_cost_usd: float = Field(default=0.0, ge=0)


MCPMethod = Literal["initialize", "tools/list", "resources/list", "prompts/list"]


class MCPInteraction(_TraceModel):
    """A discovery exchange without the client's transient JSON-RPC ID."""

    method: MCPMethod
    params: dict[str, JsonValue] = Field(default_factory=dict)
    result: JsonValue = None
    error: dict[str, JsonValue] | None = None


class Cassette(_TraceModel):
    version: Literal["1.0"] = "1.0"
    metadata: CassetteMetadata = Field(default_factory=CassetteMetadata)
    events: list[ToolCallEvent] = Field(default_factory=list)
    mcp_interactions: list[MCPInteraction] = Field(default_factory=list)

    @model_serializer(mode="wrap")
    def _serialize(self, handler: SerializerFunctionWrapHandler) -> dict[str, Any]:
        data = handler(self)
        if not self.mcp_interactions:
            data.pop("mcp_interactions", None)
        return data

    @property
    def total_latency_ms(self) -> float:
        return fsum(event.latency_ms for event in self.events)


def sum_costs(costs: Iterable[float]) -> float:
    """Sum decimal amounts before converting back to the cassette's JSON number."""
    return float(sum(Decimal(str(cost)) for cost in costs))


def _replace_file(destination: Path, content: str | bytes) -> None:
    destination.parent.mkdir(parents=True, exist_ok=True)
    binary = isinstance(content, bytes)
    stream = NamedTemporaryFile(
        mode="wb" if binary else "w",
        dir=destination.parent,
        encoding=None if binary else "utf-8",
        delete=False,
    )
    temporary = Path(stream.name)
    try:
        with stream:
            stream.write(content)
        temporary.replace(destination)
    finally:
        temporary.unlink(missing_ok=True)


def save_json(cassette: Cassette, path: str | Path) -> None:
    _replace_file(Path(path), cassette.model_dump_json(indent=2) + "\n")


def load_json(path: str | Path) -> Cassette:
    return Cassette.model_validate_json(Path(path).read_bytes())
