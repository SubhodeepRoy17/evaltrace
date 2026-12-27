"""Round-trip real SDK discovery and calls through the proxy, then disconnect."""

import asyncio
import socket
import sys
from pathlib import Path

import pytest

from evaltrace.schema import load_json


@pytest.mark.parametrize("transport", ["stdio", "http-json", "http-sse", "legacy-sse"])
def test_sdk_offline_round_trip(tmp_path: Path, transport: str) -> None:
    pytest.importorskip("mcp")
    from mcp import ClientSession, StdioServerParameters
    from mcp.client.stdio import stdio_client

    path = tmp_path / "sdk.json"
    log = tmp_path / "live.txt"
    payload = "東京 · café 🌍"

    async def exercise(mode: str, *upstream: str) -> None:
        params = StdioServerParameters(
            command=sys.executable,
            args=["-m", "evaltrace.mcp_proxy", f"--{mode}-path", str(path), *upstream],
            cwd=tmp_path,
            env={"PYTHONUTF8": "1"},
        )
        async with stdio_client(params) as streams, ClientSession(*streams) as session:
            init = await session.initialize()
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

    async def record_http() -> None:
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
                await exercise("record", "--url", url)
            finally:
                server.should_exit = True
                await task

    async def scenario() -> None:
        async with asyncio.timeout(60):
            if transport == "stdio":
                script = Path(__file__).with_name("mcp_sdk_server.py")
                await exercise("record", "--", sys.executable, str(script))
            else:
                await record_http()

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
            await exercise("replay")
            assert log.read_text(encoding="utf-8") == payload

    asyncio.run(scenario())
