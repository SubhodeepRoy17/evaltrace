import json
import subprocess
import sys
from collections.abc import Iterator
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from threading import Thread
from pathlib import Path
from typing import Any

import pytest
from typer.testing import CliRunner

from evaltrace.cli import app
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
    live = proxy(log, data, "--record-path", path)
    assert "bad input" not in json.dumps(live)
    assert log.read_bytes() == data
    echo, fail = load_json(path).events
    assert echo.args["account"] == "[REDACTED]"
    assert json.loads(fail.error)["message"] == "[REDACTED]"
    replies = proxy(log, data, "--replay-path", path)
    assert log.read_bytes() == _SETUP
    assert any(m.get("id") == 1 and m.get("result") == echo.result for m in replies)


@pytest.fixture
def remote() -> Iterator[tuple[str, list[tuple[str, str, dict, dict]]]]:
    requests = []

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, format: str, *args: Any) -> None:
            pass

        def reply(
            self, status: int, body: bytes = b"", content_type: str = "application/json"
        ) -> None:
            self.send_response(status)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def do_GET(self) -> None:
            requests.append(("GET", self.path, {}, {}))
            self.reply(
                200,
                b"event: endpoint\ndata: /messages?session=1\n\n"
                b'data: {"jsonrpc":"2.0","id":0,"result":{}}\n\n'
                b'data: {"jsonrpc":"2.0","id":7,"result":{"value":42}}\n\n',
                "text/event-stream",
            )

        def do_POST(self) -> None:
            row = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            requests.append(("POST", self.path, row, dict(self.headers)))
            if self.path == "/sse":
                self.reply(405)
                return
            if self.path == "/messages?session=1" or "id" not in row:
                self.reply(202)
                return
            response = {"jsonrpc": "2.0", "id": row["id"]}
            if row["method"] == "initialize":
                self.send_response(200)
                self.send_header("Mcp-Session-Id", "session-1")
                self.send_header("Content-Type", "application/json")
                self.end_headers()
                response["result"] = {"protocolVersion": "2025-03-26"}
                self.wfile.write(json.dumps(response, indent=2).encode())
                return
            if row["method"] == "tools/list":
                response["result"] = {"tools": []}
            elif row["params"]["name"] == "reject":
                response["error"] = {"code": -32602, "message": "invalid", "data": [1]}
            elif row["params"]["name"] == "sensitive":
                response["error"] = {
                    "code": -32602,
                    "message": "Bearer rawToken",
                    "data": [{"password": "nestedPass", "note": "tenant-456"}],
                }
            elif row["params"]["name"] == "broken":
                self.reply(502, b"private upstream error", "text/plain")
                return
            else:
                response["result"] = {"values": [1, True, None], "token": "private"}
            payload = json.dumps(response, indent=2).encode()
            if self.path == "/stream":
                body = b': keep-alive\r\n\r\ndata: {"jsonrpc":"2.0","method":"notifications/progress"}\r\n\r\nevent: message\r\n'
                body += b"".join(
                    b"data: " + part + b"\r\n" for part in payload.splitlines()
                )
                self.reply(200, body + b"\r\n", "text/event-stream; charset=utf-8")
            else:
                self.reply(200, payload)

    with ThreadingHTTPServer(("127.0.0.1", 0), Handler) as server:
        thread = Thread(target=server.serve_forever, kwargs={"poll_interval": 0.01})
        thread.start()
        try:
            yield f"http://127.0.0.1:{server.server_port}", requests
        finally:
            server.shutdown()
            thread.join()


def http_proxy(url: str, data: bytes, *args: str) -> list[dict]:
    result = CliRunner().invoke(app, ["proxy", "--url", url, *args], input=data)
    assert result.exit_code == 0, (result.output, result.exception)
    return [json.loads(line) for line in result.stdout.splitlines()]


@pytest.mark.parametrize("endpoint", ["/rpc?q=1", "/stream"])
def test_http_record_and_offline_replay(remote, tmp_path: Path, endpoint: str) -> None:
    base, requests = remote
    url = base + endpoint
    path = tmp_path / "session.json"
    live = http_proxy(
        url,
        _SETUP + call(1, "apply", inputs=[1], api_key="secret") + call("1", "reject"),
        "--record",
        str(path),
    )
    assert len(requests) == 5
    assert all(r[1] == endpoint for r in requests)
    assert requests[1][3]["Mcp-Session-Id"] == "session-1"
    assert requests[1][3]["MCP-Protocol-Version"] == "2025-03-26"
    assert "text/event-stream" in requests[0][3]["Accept"]
    assert requests[3][2]["params"]["arguments"]["api_key"] == "secret"
    if endpoint == "/stream":
        assert live[1]["method"] == "notifications/progress"
    replies = [m for m in live if "id" in m]
    assert [m["id"] for m in replies] == [0, "list", 1, "1"]
    assert replies[2]["result"]["token"] == "private"
    ok, failed = load_json(path).events
    assert ok.tool_name == "apply" and ok.latency_ms >= 0
    assert ok.args == {"inputs": [1], "api_key": "[REDACTED]"}
    assert ok.result == {"values": [1, True, None], "token": "[REDACTED]"}
    assert json.loads(failed.error) == replies[-1]["error"]
    requests.clear()
    playback = http_proxy(
        url,
        call(8, "apply", inputs=[2])
        + call("retry", "apply", inputs=[1], api_key="changed")
        + call(0, "reject")
        + call(4, "extra"),
        "--replay",
        str(path),
    )
    assert requests == []
    assert "mismatch" in playback[0]["error"]["message"]
    assert playback[1] == {"jsonrpc": "2.0", "id": "retry", "result": ok.result}
    assert playback[2]["error"] == replies[-1]["error"]
    assert playback[3]["error"]["code"] == -32000


def test_legacy_sse_endpoint(remote, tmp_path: Path) -> None:
    base, requests = remote
    path = tmp_path / "legacy.json"
    messages = http_proxy(
        base + "/sse",
        _SETUP.splitlines(keepends=True)[0] + call(7, "read"),
        "--record",
        str(path),
    )
    assert [r[:2] for r in requests] == [
        ("POST", "/sse"),
        ("GET", "/sse"),
        ("POST", "/messages?session=1"),
        ("POST", "/messages?session=1"),
    ]
    assert messages[-1]["result"] == load_json(path).events[0].result == {"value": 42}


def test_http_bad_response_and_transport_selection(remote) -> None:
    base, _ = remote
    messages = http_proxy(base, call(4, "broken") + call(5, "valid"))
    assert messages[0]["id"] == 4 and messages[0]["error"]["code"] == -32000
    assert "private" not in messages[0]["error"]["message"]
    assert messages[1]["result"]["values"] == [1, True, None]
    for args in ([], ["--url", base, "--", "server"], ["--url", "file:///invalid"]):
        assert CliRunner().invoke(app, ["proxy", *args]).exit_code == 2


def test_http_replays_stdio_trace_and_forwards_discovery(
    remote, tmp_path: Path
) -> None:
    url, requests = remote
    path = tmp_path / "cross-transport.json"
    proxy(
        tmp_path / "stdio.log",
        _SETUP + call(1, "echo") + call(2, "fail"),
        "--record-path",
        path,
    )
    messages = http_proxy(
        url, _SETUP + call(3, "echo") + call(4, "fail"), "--replay", str(path)
    )
    assert [item[2]["method"] for item in requests] == [
        "initialize",
        "notifications/initialized",
        "tools/list",
    ]
    assert messages[-2]["result"] == load_json(path).events[0].result
    assert messages[-1]["error"]["code"] == -32602


@pytest.mark.parametrize("transport", ["stdio", "http"])
def test_mcp_errors_redact_imported_data(
    imported_traces, remote, transport: str
) -> None:
    from evaltrace.schema import save_json

    left, _, secrets = imported_traces
    cassette = load_json(left)
    event = cassette.events[1]
    event.error = json.dumps(
        {
            "code": -32042,
            "message": "Bearer rawToken",
            "data": [{"password": "nestedPass", "info": "person@example.org"}],
        }
    )
    event.args = {"contact": "person@example.org"}
    cassette.events = [event]
    save_json(cassette, left)
    data = (
        call(1, "tenant-456", password="newPass", user="other@example.org")
        + call(2, event.tool_name, **event.args)
        + call(3, "sk-hiddenTool")
    )
    url, requests = remote
    if transport == "http":
        messages = http_proxy(url, data, "--replay", str(left))
        assert not requests
    else:
        messages = proxy(
            left.parent / "server.log", _SETUP + data, "--replay-path", left
        )
    errors = {m["id"]: m["error"] for m in messages if "error" in m}
    assert set(errors) == {1, 2, 3}
    assert "mismatch" in errors[1]["message"] and errors[2]["code"] == -32042
    assert errors[2]["data"][0]["password"] == "[REDACTED]"
    assert all(
        secret not in json.dumps(errors) for secret in [*secrets, "other@example.org"]
    )


def test_live_http_errors_scrub_nested_data(
    remote, tmp_path: Path, monkeypatch
) -> None:
    monkeypatch.chdir(tmp_path)
    Path("evaltrace.yaml").write_text("custom_redaction_patterns: ['tenant-[0-9]+']")
    base, _ = remote
    (reply,) = http_proxy(base, call(9, "sensitive"))
    assert reply["id"] == 9 and reply["error"]["code"] == -32602
    assert reply["error"]["data"] == [{"password": "[REDACTED]", "note": "[REDACTED]"}]
    assert "rawToken" not in json.dumps(reply)


def test_mcp_fingerprint_verification(remote, tmp_path: Path, monkeypatch) -> None:
    url, requests = remote
    path = tmp_path / "secure.json"
    monkeypatch.setenv("EVALTRACE_FINGERPRINT_KEY", "fake-hmac-key")
    http_proxy(url, call(1, "apply", password="first-pass"), "--record", str(path))
    assert (
        "first-pass" not in path.read_text() and "fake-hmac-key" not in path.read_text()
    )
    messages = http_proxy(
        url,
        call(2, "apply", password="other-pass")
        + call(3, "apply", password="first-pass"),
        "--replay",
        str(path),
    )
    assert "fingerprint" in messages[0]["error"]["message"]
    assert "other-pass" not in json.dumps(messages)
    assert "result" in messages[1] and len(requests) == 1
