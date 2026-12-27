"""Exercise the public MCP proxy with real pipes and loopback HTTP."""

import asyncio
import json
import sys
from collections.abc import Iterator
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from threading import Thread

import pytest
from typer.testing import CliRunner

from evaltrace.cli import app
from evaltrace.schema import load_json


def test_official_sdk_stdio_round_trip(tmp_path: Path) -> None:
    pytest.importorskip("mcp", reason="optional official MCP Python SDK")
    from mcp import ClientSession, StdioServerParameters
    from mcp.client.stdio import stdio_client

    server = tmp_path / "sdk_server.py"
    server.write_text(
        """from pathlib import Path
from mcp.server.fastmcp import FastMCP

app = FastMCP("compatibility")

@app.tool()
def echo(text: str) -> str:
    with Path("live.txt").open("a", encoding="utf-8") as log:
        log.write(text)
    return text

app.run(transport="stdio")
""",
        encoding="utf-8",
    )
    path = tmp_path / "sdk.json"
    payload = "東京 · café 🌍"

    async def exercise(mode: str) -> None:
        params = StdioServerParameters(
            command=sys.executable,
            args=[
                "-m",
                "evaltrace.mcp_proxy",
                f"--{mode}-path",
                str(path),
                *(["--", sys.executable, str(server)] if mode == "record" else []),
            ],
            cwd=tmp_path,
            env={"PYTHONUTF8": "1"},
        )
        async with asyncio.timeout(60):
            async with (
                stdio_client(params) as streams,
                ClientSession(*streams) as session,
            ):
                await session.initialize()
                tools = await session.list_tools()
                assert [tool.name for tool in tools.tools] == ["echo"]
                result = await session.call_tool("echo", {"text": payload})
                assert not result.isError and result.content[0].text == payload

    asyncio.run(exercise("record"))
    (event,) = load_json(path).events
    assert event.tool_name == "echo" and event.args == {"text": payload}
    asyncio.run(exercise("replay"))
    assert (tmp_path / "live.txt").read_text(encoding="utf-8") == payload


@pytest.fixture(params=["application/json", "text/event-stream"])
def endpoint(request: pytest.FixtureRequest) -> Iterator[tuple[str, list[int]]]:
    """Serve the same sequence of failures and recovery over JSON and SSE."""
    received: list[int] = []
    media_type = request.param

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, format: str, *args: object) -> None:
            pass

        def do_POST(self) -> None:
            message = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            rpc_id = message["id"]
            received.append(rpc_id)
            reply = {"jsonrpc": "2.0", "id": rpc_id, "result": {"text": "成功 🌐"}}
            if rpc_id == 1:
                body = b'{"private":"sk-truncated"'
            elif rpc_id == 2:
                body = b'{"jsonrpc":"2.0","id":999,"result":"sk-unexpected"}'
            elif rpc_id == 3:
                body = b'{"jsonrpc":"2.0","id":3,"result":"\xff"}'
            elif rpc_id == 4:
                body = json.dumps(
                    {
                        "jsonrpc": "2.0",
                        "id": rpc_id,
                        "error": {
                            "code": -32602,
                            "message": "Bearer fakeToken",
                            "data": {"password": "hiddenPass"},
                        },
                    }
                ).encode()
            else:
                body = json.dumps(reply, ensure_ascii=False).encode("utf-8")
            if media_type == "text/event-stream":
                body = (
                    b": heartbeat\r\nid: 7\r\nevent: message\r\ndata: "
                    + body
                    + b"\r\n\r\n"
                )
            self.send_response(200)
            self.send_header("Content-Type", media_type + "; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

    with ThreadingHTTPServer(("127.0.0.1", 0), Handler) as server:
        thread = Thread(target=server.serve_forever, kwargs={"poll_interval": 0.01})
        thread.start()
        try:
            yield f"http://127.0.0.1:{server.server_port}/mcp", received
        finally:
            server.shutdown()
            thread.join()


def call(rpc_id: int, **arguments: str) -> bytes:
    message = {
        "jsonrpc": "2.0",
        "id": rpc_id,
        "method": "tools/call",
        "params": {"name": "lookup", "arguments": arguments},
    }
    return json.dumps(message).encode() + b"\n"


def test_transport_recovers_and_replay_rejects_secrets(
    endpoint: tuple[str, list[int]], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.chdir(tmp_path)
    url, received = endpoint
    path = tmp_path / "transport.json"
    runner = CliRunner()
    stored_contact = "tester@example.org"
    live = runner.invoke(
        app,
        ["proxy", "--url", url, "--record", str(path)],
        input=call(1, query=stored_contact)
        + b"".join(call(i, query=str(i)) for i in range(2, 6)),
    )
    assert live.exit_code == 0, live.output
    assert received == [1, 2, 3, 4, 5]
    replies = [json.loads(line) for line in live.stdout.splitlines()]
    assert [r["id"] for r in replies] == received
    assert all(r["error"]["code"] == -32000 for r in replies[:3])
    assert replies[3]["error"]["code"] == -32602
    assert replies[4]["result"] == {"text": "成功 🌐"}
    events = load_json(path).events
    assert events[0].args == {"query": "[REDACTED]"}
    assert stored_contact not in path.read_text(encoding="utf-8")
    assert len(events) == 5 and events[-1].result == replies[-1]["result"]
    assert [json.loads(e.error) for e in events[:4]] == [
        r["error"] for r in replies[:4]
    ]
    for secret in ("sk-truncated", "sk-unexpected", "fakeToken", "hiddenPass"):
        assert secret not in live.output and secret not in path.read_text(
            encoding="utf-8"
        )

    # A mismatch must stay local, hide both sides, and leave the first call available.
    received.clear()
    playback = runner.invoke(
        app,
        ["proxy", "--url", url, "--replay", str(path)],
        input=call(6, password="actualPass", query="Bearer actualToken")
        + call(7, query=stored_contact),
    )
    assert playback.exit_code == 0, playback.output
    mismatch, retry = map(json.loads, playback.stdout.splitlines())
    assert "mismatch" in mismatch["error"]["message"]
    assert retry["id"] == 7 and retry["error"] == replies[0]["error"]
    for secret in (stored_contact, "actualPass", "actualToken"):
        assert secret not in playback.output
    assert not received
