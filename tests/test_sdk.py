import asyncio
import inspect
import json
from pathlib import Path

import pytest

from evaltrace import (
    CassetteMismatchError,
    EvalTraceSession,
    record,
    replay,
    trace,
    wrap_tools,
)
from evaltrace.adapters import export_jsonl, import_jsonl
from evaltrace.policy import Policy
from evaltrace.privacy import sanitize
from evaltrace.schema import load_json


def test_registry_uses_keys_and_preserves_callables(tmp_path: Path) -> None:
    live = []

    def scale(value: int) -> int:
        live.append(value)
        return value * 2

    async def collect(*, data: list[int]) -> dict[str, list[int]]:
        live.extend(data)
        return {"items": data}

    registry = {"math.scale": scale, "v2/collect": collect}
    tools = wrap_tools(registry)
    assert registry == {"math.scale": scale, "v2/collect": collect}
    assert tools is not registry
    assert inspect.signature(tools["math.scale"]) == inspect.signature(scale)
    assert inspect.iscoroutinefunction(tools["v2/collect"])
    path = tmp_path / "custom.json"
    for context in (record(path), replay(path)):
        with context:
            assert tools["math.scale"](3) == 6
            assert asyncio.run(tools["v2/collect"](data=[4])) == {"items": [4]}
    assert live == [3, 4]
    assert [e.tool_name for e in load_json(path).events] == list(registry)
    assert "metadata" not in json.loads(path.read_text())["events"][0]


def test_metadata_is_dynamic_redacted_and_record_only(tmp_path: Path) -> None:
    observed = []
    labels = ["first"]

    def attributes(value: int) -> dict:
        observed.append(value)
        return {"labels": labels, "token": "secret", "note": "org-42", "size": value}

    @trace(name="transform.v2", metadata=attributes)
    def transform(value: int) -> int:
        return value + 1

    path = tmp_path / "events.json"
    with record(path, policy=Policy(custom_redaction_patterns=[r"org-\d+"])):
        assert transform(1) == 2
        labels.append("next")
        assert transform(value=2) == 3
    with replay(path):
        assert transform(value=1) == 2
        assert transform(2) == 3
    assert observed == [1, 2]
    cassette = load_json(path)
    first, second = cassette.events
    assert first.tool_name == "transform.v2"
    assert first.args == {"value": 1}
    assert first.metadata == {
        "labels": ["first"],
        "token": "[REDACTED]",
        "note": "[REDACTED]",
        "size": 1,
    }
    assert second.metadata["labels"] == labels
    export_jsonl(cassette, tmp_path / "events.jsonl")
    assert import_jsonl(tmp_path / "events.jsonl") == cassette
    second.metadata["contact"] = "user@example.org"
    assert sanitize(cassette, ()).events[1].metadata["contact"] == "[REDACTED]"


def test_methods_and_plain_parameters(tmp_path: Path) -> None:
    live = []

    class Tools:
        @trace(name="read", metadata=lambda: {"source": "cache"})
        async def fetch(self, key: str) -> str:
            live.append(key)
            return key

        @classmethod
        @trace(metadata={"kind": "class"})
        def convert(cls, value: int) -> str:
            return str(value)

        @trace()
        @staticmethod
        def identity(self: int) -> int:
            return self

    @trace
    def plain(self: str) -> str:
        return self

    path = tmp_path / "methods.json"
    for context in (record(path), replay(path)):
        with context:
            assert asyncio.run(Tools().fetch("key")) == "key"
            assert Tools.convert(3) == "3"
            assert Tools.identity(4) == 4
            assert plain("input") == "input"
    assert live == ["key"]
    events = load_json(path).events
    assert [e.args for e in events] == [
        {"key": "key"},
        {"value": 3},
        {"self": 4},
        {"self": "input"},
    ]
    assert events[0].metadata == {"source": "cache"}
    assert events[1].metadata == {"kind": "class"}


def test_session_modes(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    live = []
    path = tmp_path / "nested" / "trace.json"
    session = EvalTraceSession()

    @trace(name="custom")
    def compute(n: int) -> int:
        live.append(n)
        return n + 1

    monkeypatch.delenv("EVALTRACE_MODE", raising=False)
    monkeypatch.setenv("EVALTRACE_CASSETTE", str(path))
    with session:
        assert compute(0) == 1
    assert not path.exists()
    monkeypatch.setenv("EVALTRACE_MODE", "record")
    with session as cassette:
        assert compute(1) == 2
    assert load_json(path) == cassette
    original = path.read_bytes()
    monkeypatch.setenv("EVALTRACE_MODE", "replay")
    with session:
        assert compute(1) == 2
    with pytest.raises(CassetteMismatchError), session:
        compute(3)
    monkeypatch.setenv("EVALTRACE_MODE", "off")
    with session:
        assert compute(4) == 5
    assert live == [0, 1, 4]
    assert path.read_bytes() == original


@pytest.mark.parametrize("mode", ["unknown", "record", "replay"])
def test_session_configuration_errors(
    mode: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("EVALTRACE_MODE", mode)
    monkeypatch.delenv("EVALTRACE_CASSETTE", raising=False)
    with pytest.raises(ValueError, match="EVALTRACE_"), EvalTraceSession():
        pytest.fail("Invalid settings must fail before calling tools")


def test_wrap_decorated_bound_tool_once(tmp_path: Path) -> None:
    class Counter:
        def __init__(self) -> None:
            self.calls = 0

        @trace(name="original", metadata=lambda self, n: {"calls": self.calls})
        def increment(self, n: int) -> int:
            self.calls += n
            return self.calls

    counter = Counter()
    tools = wrap_tools({"increment.v1": counter.increment})
    path = tmp_path / "counter.json"
    with record(path) as cassette:
        assert tools["increment.v1"](3) == 3
    (event,) = cassette.events
    assert event.tool_name == "increment.v1"
    assert event.args == {"n": 3}
    assert event.metadata == {"calls": 0}
    with replay(path):
        assert tools["increment.v1"](3) == 3
    assert counter.calls == 3
