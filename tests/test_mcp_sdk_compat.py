"""Round-trip real SDK discovery and calls through the proxy, then disconnect."""

import asyncio
import json
import subprocess
import socket
import sys
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from threading import Thread

import pytest
from typer.testing import CliRunner

from evaltrace.cli import app

from evaltrace.schema import load_json


@pytest.mark.parametrize("transport", ["stdio", "http-json", "http-sse", "legacy-sse"])
def test_sdk_offline_round_trip(tmp_path: Path, transport: str) -> None:
    pytest.importorskip("mcp")
    from mcp import ClientSession, McpError, StdioServerParameters
    from mcp.shared.version import SUPPORTED_PROTOCOL_VERSIONS
    from mcp.client.stdio import stdio_client

    path = tmp_path / "sdk.json"
    log = tmp_path / "live.txt"
    payload = "東京 · café 🌍"

    async def exercise(mode: str, *upstream: str) -> str:
        params = StdioServerParameters(
            command=sys.executable,
            args=["-m", "evaltrace.mcp_proxy", f"--{mode}-path", str(path), *upstream],
            cwd=tmp_path,
            env={"PYTHONUTF8": "1"},
        )
        async with stdio_client(params) as streams, ClientSession(*streams) as session:
            init = await session.initialize()
            assert init.protocolVersion in SUPPORTED_PROTOCOL_VERSIONS
            assert init.serverInfo.name == "compatibility"
            tools = await session.list_tools()
            (tool,) = tools.tools
            assert tool.name == "echo"
            assert set(tool.inputSchema["required"]) == {"text", "password"}
            result = await session.call_tool(
                "echo", {"text": payload, "password": "fake-password-value"}
            )
            suffix = "Bearer fake-response-token" if mode == "record" else "[REDACTED]"
            assert (
                not result.isError and result.content[0].text == f"{payload} {suffix}"
            )

            if mode == "replay":
                with pytest.raises(McpError) as caught:
                    await session.call_tool(
                        "echo", {"text": "user@example.org", "password": "extra-secret"}
                    )
                assert caught.value.error.code == -32000
                assert "exhausted" in str(caught.value)
                error = str(caught.value)
                assert "extra-secret" not in error and "example.org" not in error
                await session.send_ping()
            return init.protocolVersion

    async def record_http() -> str:
        import uvicorn
        from mcp_sdk_server import make_server

        sdk = make_server(log, json_response=transport == "http-json")
        legacy = transport == "legacy-sse"
        app = sdk.sse_app() if legacy else sdk.streamable_http_app()
        server = uvicorn.Server(uvicorn.Config(app, log_level="error", ws="none"))
        with socket.socket() as sock:
            sock.bind(("127.0.0.1", 0))
            url = (
                f"http://127.0.0.1:{sock.getsockname()[1]}/{'sse' if legacy else 'mcp'}"
            )
            task = asyncio.create_task(server.serve(sockets=[sock]))
            try:
                while not server.started:
                    if task.done():
                        await task
                        pytest.fail("SDK server stopped during startup")
                    await asyncio.sleep(0.01)
                return await exercise("record", "--url", url)
            finally:
                server.should_exit = True
                await task

    async def scenario() -> None:
        async with asyncio.timeout(60):
            if transport == "stdio":
                script = Path(__file__).with_name("mcp_sdk_server.py")
                version = await exercise("record", "--", sys.executable, str(script))
            else:
                version = await record_http()

            raw = path.read_text(encoding="utf-8")
            assert "fake-password-value" not in raw and "fake-response-token" not in raw
            cassette = load_json(path)
            assert {i.method for i in cassette.mcp_interactions} >= {
                "initialize",
                "tools/list",
            }
            (event,) = cassette.events
            assert event.tool_name == "echo"
            assert event.args == {"text": payload, "password": "[REDACTED]"}
            assert await exercise("replay") == version
            assert log.read_text(encoding="utf-8") == payload

    asyncio.run(scenario())


# These wire-level tests also run on base installs. The SDK cannot emit malformed
# envelopes or deliberately drop a connection halfway through a response.
_INVALID = (
    b'{"password":"private-value",\n'
    b'{"jsonrpc":"2.0","id":1,"method":"ping","params":{"a":NaN}}\n'
    b"[]\n"
    b'{"jsonrpc":"2.0","id":2,"method":"tools/call","params":{"name":false}}\n'
    b'{"jsonrpc":"1.0","method":"ping","id":2}\n'
    b'{"jsonrpc":"2.0","method":7,"id":3}\n'
    b'{"jsonrpc":"2.0","method":"tools/call","id":true}\n'
    b'{"jsonrpc":"2.0","method":"initialize","params":{"protocolVersion":42},"id":4}\n'
    b'{"jsonrpc":"2.0","method":"ping","params":"sk-secret","id":5}\n'
    b'{"jsonrpc":"2.0","id":6,"error":{"message":"user@example.org"}}\n'
)
_INIT = b'{"jsonrpc":"2.0","id":10,"method":"initialize","params":{"protocolVersion":"2099-01-01"}}\n'
_CALL = b'{"jsonrpc":"2.0","id":11,"method":"tools/call","params":{"name":"lookup","arguments":{"password":"private-value"}}}\n'
_REPLY = b'{"jsonrpc":"2.0","id":10,"result":{"protocolVersion":"2025-03-26"}}'


def check_responses(output: str, path: Path | None) -> None:
    *rejected, init, failed = [json.loads(line) for line in output.splitlines()]
    assert [row["error"]["code"] for row in rejected] == [-32700] * 2 + [-32600] * 8
    assert all(row["id"] is None for row in rejected)
    assert init == json.loads(_REPLY)
    assert failed["id"] == 11 and failed["error"]["code"] == -32000
    if path:
        cassette = load_json(path)
        (event,) = cassette.events
        assert event.error and json.loads(event.error) == failed["error"]
        output += path.read_text(encoding="utf-8")
    for private in ("private-value", "sk-secret", "user@example.org"):
        assert private not in output


@pytest.mark.parametrize("recording", [True, False])
def test_stdio_invalid_input_then_eof(tmp_path: Path, recording: bool) -> None:
    path = tmp_path / "stdio.json" if recording else None
    script = f"""
import sys
assert sys.stdin.buffer.readline() == {_INIT!r}
print({_REPLY.decode()!r}, flush=True)
assert sys.stdin.buffer.readline() == {_CALL!r}
"""
    proc = subprocess.run(
        [
            sys.executable,
            "-m",
            "evaltrace.mcp_proxy",
            *(["--record-path", str(path)] if path else []),
            "--",
            sys.executable,
            "-c",
            script,
        ],
        input=_INVALID + _INIT + _CALL,
        capture_output=True,
        check=True,
        timeout=25,
    )
    assert "disconnected" in proc.stdout.decode()
    check_responses(proc.stdout.decode(), path)
    if path:
        result = CliRunner().invoke(
            app, ["proxy", "--replay", str(path)], input=_INVALID + _INIT + _CALL
        )
        assert result.exit_code == 0
        check_responses(result.stdout, path)


@pytest.mark.parametrize("transport", ["http-json", "http-sse", "legacy-sse"])
@pytest.mark.parametrize("recording", [True, False])
def test_http_negotiation_then_disconnect(
    tmp_path: Path, transport: str, recording: bool
) -> None:
    received = []
    path = tmp_path / "http.json" if recording else None

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, format: str, *args: object) -> None:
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
            self.reply(
                200,
                b"event: endpoint\ndata: /messages\n\ndata: " + _REPLY + b"\n\n",
                "text/event-stream",
            )

        def do_POST(self) -> None:
            payload = self.rfile.read(int(self.headers["Content-Length"]))
            if self.path == "/legacy-sse":
                self.reply(405)
                return
            received.append((payload, self.headers.get("MCP-Protocol-Version")))
            if self.path == "/messages":
                self.reply(202)
            elif self.path == "/http-sse":
                body = (
                    b"data: " + _REPLY + b"\n\n"
                    if payload == _INIT
                    else b": heartbeat\n\n"
                )
                self.reply(200, body, "text/event-stream")
            elif payload == _INIT:
                self.reply(200, _REPLY)
            # Otherwise close the HTTP connection without sending a response.

    with ThreadingHTTPServer(("127.0.0.1", 0), Handler) as server:
        thread = Thread(target=server.serve_forever, kwargs={"poll_interval": 0.01})
        thread.start()
        try:
            url = f"http://127.0.0.1:{server.server_port}/{transport}"
            args = ["proxy", "--url", url]
            if path:
                args += ["--record", str(path)]
            result = CliRunner().invoke(app, args, input=_INVALID + _INIT + _CALL)
        finally:
            server.shutdown()
            thread.join()
    assert result.exit_code == 0, result.output
    assert received == [(_INIT, None), (_CALL, "2025-03-26")]
    check_responses(result.stdout, path)


def test_http_timeout_is_sanitized_and_recorded(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def timeout(*args: object, **kwargs: object) -> None:
        raise TimeoutError("Bearer sk-secret user@example.org")

    monkeypatch.setattr("evaltrace.mcp_http.HTTPConnection.request", timeout)
    path = tmp_path / "timeout.json"
    result = CliRunner().invoke(
        app,
        ["proxy", "--url", "http://127.0.0.1/mcp", "--record", str(path)],
        input=_CALL,
    )
    assert result.exit_code == 0
    response = json.loads(result.stdout)
    assert response["id"] == 11 and response["error"]["code"] == -32000
    assert "timed out" in response["error"]["message"]
    assert json.loads(load_json(path).events[0].error) == response["error"]
    for secret in ("sk-secret", "example.org", "private-value"):
        assert secret not in result.output + path.read_text(encoding="utf-8")
