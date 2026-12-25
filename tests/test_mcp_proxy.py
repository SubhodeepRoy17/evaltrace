import json
import subprocess
import sys
from pathlib import Path
from typing import Any

from evaltrace.schema import load_json

_SERVER = Path(__file__).with_name("mock_mcp_server.py")
_SETUP = (
    b'{"jsonrpc":"2.0", "id":0, "method":"initialize","params":{}}\n'
    b'{"jsonrpc":"2.0","method":"notifications/initialized"}\n'
    b'{"jsonrpc":"2.0","method":"tools/list","id":"list"}\n'
)


def call(rpc_id: int | str, name: str, **args: Any) -> bytes:
    return (
        json.dumps(
            {
                "jsonrpc": "2.0",
                "id": rpc_id,
                "method": "tools/call",
                "params": {"name": name, "arguments": args},
            }
        ).encode()
        + b"\n"
    )


def proxy(log: Path, data: bytes, *options: str | Path) -> list[dict[str, Any]]:
    result = subprocess.run(
        [
            sys.executable,
            "-m",
            "evaltrace.mcp_proxy",
            *options,
            "--",
            sys.executable,
            _SERVER,
            log,
        ],
        input=data,
        capture_output=True,
        timeout=25,
        check=True,
    )
    assert (
        b'{"jsonrpc":"2.0", "method":"notifications/tools/list_changed"}\n'
        in result.stdout
    )
    messages = [json.loads(line) for line in result.stdout.splitlines()]
    assert [m["id"] for m in messages if "id" in m and m["id"] in (0, "list")] == [
        0,
        "list",
    ]
    return messages


def test_passthrough(tmp_path: Path) -> None:
    log = tmp_path / "server.log"
    data = _SETUP + call(1, "echo") + call(2, "fail")
    messages = proxy(log, data)
    assert log.read_bytes() == data
    assert messages[-1]["result"]["token"] == "hidden"


def test_record_replay_out_of_order_and_mismatch(tmp_path: Path) -> None:
    log = tmp_path / "server.log"
    path = tmp_path / "calls.json"
    data = _SETUP + call(1, "echo", value=1, api_key="private") + call("1", "fail")
    live = proxy(log, data, "--record-path", path)
    assert log.read_bytes() == data
    assert [message["id"] for message in live[-2:]] == ["1", 1]
    assert live[-1]["result"]["token"] == "hidden"
    assert "hidden" not in path.read_text() and "private" not in path.read_text()
    echo, fail = load_json(path).events
    assert echo.tool_name == "echo" and echo.latency_ms >= 0
    assert echo.args == {"value": 1, "api_key": "[REDACTED]"}
    assert echo.result["content"] == live[-1]["result"]["content"]
    assert fail.tool_name == "fail" and json.loads(fail.error) == live[-2]["error"]

    replay_data = (
        _SETUP
        + call(10, "echo", value=True, api_key="new")
        + call(11, "echo", api_key="new", value=1)
        + call("next", "fail")
        + call(12, "extra")
    )
    replies = proxy(log, replay_data, "--replay-path", path)
    assert log.read_bytes() == _SETUP
    by_id = {m["id"]: m for m in replies if "id" in m}
    assert len(replies) == 7
    assert "mismatch" in by_id[10]["error"]["message"]
    assert by_id[11]["result"] == echo.result
    assert by_id["next"]["error"] == live[-2]["error"]
    assert by_id[12]["error"]["code"] == -32000
    assert by_id[0] == live[0] and by_id["list"] == live[2]


def test_proxy_custom_redaction(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.chdir(tmp_path)
    Path("evaltrace.yaml").write_text(
        "custom_redaction_patterns: ['acct-[0-9]+', 'bad input']"
    )
    path = tmp_path / "calls.json"
    log = tmp_path / "server.log"
    data = _SETUP + call(1, "echo", account="acct-123") + call(2, "fail")
    proxy(log, data, "--record-path", path)
    assert log.read_bytes() == data
    echo, fail = load_json(path).events
    assert echo.args["account"] == "[REDACTED]"
    assert json.loads(fail.error)["message"] == "[REDACTED]"
    replies = proxy(log, data, "--replay-path", path)
    assert log.read_bytes() == _SETUP
    assert any(m.get("id") == 1 and m.get("result") == echo.result for m in replies)
