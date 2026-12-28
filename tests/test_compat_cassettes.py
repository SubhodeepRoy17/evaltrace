"""Historical wire shapes, independent of the current Pydantic serializer."""

import json
from pathlib import Path

import pytest
from typer.testing import CliRunner

from evaltrace.cli import app
from evaltrace.diff import diff_cassettes
from evaltrace.recorder import trace
from evaltrace.replayer import replay
from evaltrace.schema import load_json

_TIMESTAMP = "2025-01-02T03:04:05Z"
_RESULT = {"content": [{"type": "text", "text": "available"}]}
_INIT = {
    "protocolVersion": "2025-03-26",
    "serverInfo": {"name": "inventory", "version": "1"},
    "capabilities": {"tools": {}},
}
_LIST = {
    "tools": [
        {
            "name": "lookup",
            "inputSchema": {
                "type": "object",
                "properties": {"sku": {"type": "string"}},
            },
        }
    ]
}


@pytest.fixture(params=["v1.0.0", "v1.2.0", "v1.3.0"])
def historical(
    request: pytest.FixtureRequest, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> Path:
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("EVALTRACE_FINGERPRINT_KEY", raising=False)
    # The package version changed while the on-disk format stayed at 1.0.
    event = {
        "id": "1",
        "tool_name": "lookup",
        "args": {"sku": "ABC"},
        "result": _RESULT,
        "error": None,
        "latency_ms": 4.5,
        "timestamp": _TIMESTAMP,
    }
    data = {
        "version": "1.0",
        "metadata": {
            "model": "test",
            "prompt_hash": "abc",
            "timestamp": _TIMESTAMP,
            "total_tokens": 20,
            "total_cost_usd": 0.02,
        },
        "events": [event],
    }
    if request.param == "v1.2.0":
        event["metadata"] = {"step": 1}
    if request.param == "v1.3.0":
        data["mcp_interactions"] = [
            {
                "method": "initialize",
                "params": {"protocolVersion": "2025-03-26"},
                "result": _INIT,
                "error": None,
            },
            {"method": "tools/list", "params": {}, "result": _LIST, "error": None},
        ]
    path = tmp_path / f"{request.param}.json"
    path.write_text(json.dumps(data), encoding="utf-8")
    return path


def test_historical_cassette(historical: Path) -> None:
    original = historical.read_bytes()
    cassette = load_json(historical)
    (event,) = cassette.events
    assert event.args_fingerprint is None
    assert event.metadata == ({"step": 1} if historical.stem == "v1.2.0" else {})
    assert len(cassette.mcp_interactions) == (2 if historical.stem == "v1.3.0" else 0)
    assert cassette.total_latency_ms == 4.5
    candidate = load_json(historical)
    unchanged = diff_cassettes(cassette, candidate)
    assert unchanged.passed and not unchanged.arg_diffs and not unchanged.result_diffs
    candidate.events[0].result = {"content": [{"type": "text", "text": "sold"}]}
    changed = diff_cassettes(cassette, candidate)
    assert changed.passed  # Result changes are advisory by default.
    assert [d.path for d in changed.result_diffs] == ["/content/0/text"]

    runner = CliRunner()
    check = runner.invoke(app, ["doctor", str(historical), "--quiet"])
    assert check.exit_code == 0 and not check.output

    @trace
    def lookup(sku: str) -> dict[str, list[dict[str, str]]]:
        pytest.fail("Replay executed the live tool")

    with replay(historical):
        assert lookup("ABC") == _RESULT

    if historical.stem == "v1.3.0":
        calls = [
            ("initialize", {"protocolVersion": "2025-03-26"}),
            ("tools/list", {}),
            ("tools/call", {"name": "lookup", "arguments": {"sku": "ABC"}}),
        ]
        messages = "".join(
            json.dumps({"jsonrpc": "2.0", "id": i, "method": method, "params": params})
            + "\n"
            for i, (method, params) in enumerate(calls, 1)
        )
        replayed = runner.invoke(
            app, ["proxy", "--replay", str(historical)], input=messages
        )
        assert replayed.exit_code == 0, replayed.output
        assert [
            json.loads(line)["result"] for line in replayed.output.splitlines()
        ] == [_INIT, _LIST, _RESULT]
    assert historical.read_bytes() == original
