import asyncio
import inspect
import json
from collections.abc import Iterator
from pathlib import Path

import pytest
from pydantic import ValidationError

from evaltrace.recorder import record, trace
from evaltrace.schema import (
    Cassette,
    CassetteMetadata,
    ToolCallEvent,
    load_json,
    save_json,
)


def test_sync_snapshots_and_nested_recordings(tmp_path: Path) -> None:
    @trace
    def append(items: list[int], *, value: int) -> list[int]:
        items.append(value)
        return items

    items = append([], value=1)
    with record(tmp_path / "outer.json", metadata={"model": "mock"}) as cassette:
        assert append(items, value=2) is items
        with record(tmp_path / "inner.json"):
            append(items, value=3)
        append(items, value=4)
    append(items, value=5)

    assert load_json(tmp_path / "outer.json") == cassette
    assert cassette.metadata.model == "mock"
    first, second = cassette.events
    assert first.tool_name == "append"
    assert first.args == {"items": [1], "value": 2}
    assert first.result == [1, 2]
    assert first.error is None
    assert first.latency_ms >= 0
    assert first.id != second.id
    assert second.result == [1, 2, 3, 4]
    assert load_json(tmp_path / "inner.json").events[0].result == [1, 2, 3]


def test_async_invocation_order_and_error(tmp_path: Path) -> None:
    path = tmp_path / "async.json"
    failure = ValueError("no room")

    async def run() -> None:
        ready = asyncio.Event()

        @trace
        async def lookup(city: str) -> str:
            if city == "London":
                await ready.wait()
                return city
            ready.set()
            raise failure

        assert inspect.iscoroutinefunction(lookup)
        with record(path):
            results = await asyncio.gather(
                lookup("London"), lookup("Paris"), return_exceptions=True
            )
            assert results == ["London", failure]

    asyncio.run(run())
    first, second = load_json(path).events
    assert first.args == {"city": "London"}
    assert first.result == "London"
    assert second.error == "ValueError: no room"
    assert second.result is None


def test_uncaught_error_is_saved_and_reraised(tmp_path: Path) -> None:
    failure = RuntimeError("denied Bearer private.123")

    @trace
    def fail() -> None:
        raise failure

    path = tmp_path / "failure.json"
    with pytest.raises(RuntimeError) as caught, record(path):
        fail()
    assert caught.value is failure
    assert load_json(path).events[0].error == "RuntimeError: denied [REDACTED]"


def test_redacts_only_recorded_data(tmp_path: Path) -> None:
    @trace
    def fetch(api_key: str, data: list[dict[str, str]]) -> dict[str, str]:
        assert api_key == "raw-key"
        return {"message": "sk-test-123 token=raw-query", "safe": "visible"}

    path = tmp_path / "secret.json"
    data = [{"Token": "raw-token", "header": "Bearer raw.jwt+abc=="}]
    with record(path, metadata={"model": "sk-model-secret"}):
        result = fetch("raw-key", data)
    assert data[0]["Token"] == "raw-token"
    assert result["message"] == "sk-test-123 token=raw-query"
    contents = path.read_text()
    for secret in (
        "raw-key",
        "raw-token",
        "raw.jwt",
        "sk-test-123",
        "raw-query",
        "sk-model-secret",
    ):
        assert secret not in contents
    event = load_json(path).events[0]
    assert event.args["api_key"] == "[REDACTED]"
    assert event.result == {"message": "[REDACTED] token=[REDACTED]", "safe": "visible"}


def test_json_round_trip_and_strict_validation(tmp_path: Path) -> None:
    cassette = Cassette(
        metadata=CassetteMetadata(
            model="mock", prompt_hash="abc", total_tokens=12, total_cost_usd=0.01
        ),
        events=[
            ToolCallEvent(id="1", tool_name="search", args={}, result=[True, None])
        ],
    )
    path = tmp_path / "nested" / "test.json"
    save_json(cassette, path)
    assert load_json(path) == cassette
    payload = json.loads(path.read_text())
    payload["metadata"]["total_tokens"] = "12"
    payload["events"][0]["unknown"] = True
    path.write_text(json.dumps(payload))
    with pytest.raises(ValidationError) as caught:
        load_json(path)
    assert {error["loc"] for error in caught.value.errors()} == {
        ("metadata", "total_tokens"),
        ("events", 0, "unknown"),
    }


def test_recording_does_not_consume_iterators(tmp_path: Path) -> None:
    @trace
    def identity(items: Iterator[int]) -> Iterator[int]:
        return items

    items = (i for i in range(3))
    with record(tmp_path / "iterator.json") as cassette:
        assert identity(items) is items
    assert list(items) == [0, 1, 2]
    assert cassette.events[0].result == "[UNSERIALIZABLE]"


def test_write_error_does_not_mask_tool_failure(tmp_path: Path) -> None:
    @trace
    def fail() -> None:
        raise ValueError("tool failed")

    with pytest.raises(ValueError, match="tool failed") as caught, record(tmp_path):
        fail()
    assert "Could not save cassette" in caught.value.__notes__[0]
