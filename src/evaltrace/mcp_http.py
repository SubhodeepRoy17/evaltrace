"""Request-driven MCP Streamable HTTP and legacy HTTP+SSE transport."""

import json
from collections.abc import Iterator
from contextlib import ExitStack, contextmanager
from http.client import HTTPConnection, HTTPException, HTTPResponse, HTTPSConnection
from typing import Any
from urllib.parse import urljoin, urlsplit


def _events(response: HTTPResponse) -> Iterator[tuple[str, str]]:
    """Dispatch SSE data on blank lines, ignoring keepalives and event IDs."""
    event = "message"
    data: list[str] = []
    for raw in response:
        line = raw.decode("utf-8").rstrip("\r\n")
        if not line:
            if data:
                yield event, "\n".join(data)
            event, data = "message", []
            continue
        field, _, value = line.partition(":")
        if field == "event":
            event = value.removeprefix(" ")
        elif field == "data":
            data.append(value.removeprefix(" "))


@contextmanager
def _request(
    url: str, headers: dict[str, str], body: bytes | None = None
) -> Iterator[HTTPResponse]:
    parts = urlsplit(url)
    connection = HTTPSConnection if parts.scheme == "https" else HTTPConnection
    client = connection(parts.hostname, parts.port, timeout=30)
    try:
        target = parts.path or "/"
        if parts.query:
            target += "?" + parts.query
        client.request("GET" if body is None else "POST", target, body, headers)
        with client.getresponse() as response:
            yield response
    finally:
        client.close()


class HTTPTransport:
    """Keep the negotiated session and lazily open any legacy SSE stream."""

    def __init__(self, url: str, stack: ExitStack) -> None:
        parts = urlsplit(url)
        if (
            parts.scheme not in ("http", "https")
            or not parts.hostname
            or parts.port == 0
            or parts.username is not None
            or parts.fragment
        ):
            raise ValueError(
                "Expected an HTTP or HTTPS MCP URL without credentials or a fragment"
            )
        self.url = url
        self.stack = stack
        self.headers = {
            "Content-Type": "application/json",
            "Accept": "application/json, text/event-stream",
        }
        self.stream: Iterator[tuple[str, str]] | None = None

    def _open_legacy(self) -> None:
        response = self.stack.enter_context(
            _request(self.url, {"Accept": "text/event-stream"})
        )
        if (
            response.status != 200
            or response.headers.get_content_type() != "text/event-stream"
        ):
            raise HTTPException("Expected an SSE endpoint")
        events = _events(response)
        kind, path = next(events, ("", ""))
        endpoint = urljoin(self.url, path)
        # Never send tool inputs to a different origin advertised by a server.
        if (
            kind != "endpoint"
            or not path
            or urlsplit(endpoint)[:2] != urlsplit(self.url)[:2]
        ):
            raise HTTPException("Invalid SSE endpoint")
        self.url = endpoint
        self.stream = events

    def exchange(
        self, request: dict[str, Any], line: bytes
    ) -> Iterator[dict[str, Any]]:
        """Forward progress messages and stop as soon as the matching reply arrives."""
        initialize = request.get("method") == "initialize"
        with _request(self.url, self.headers, line) as response:
            if (
                initialize
                and self.stream is None
                and response.status in (400, 404, 405)
            ):
                response.close()
                self._open_legacy()
                yield from self.exchange(request, line)
                return
            if initialize and (session := response.getheader("Mcp-Session-Id")):
                self.headers["Mcp-Session-Id"] = session
            if "id" not in request or "method" not in request:
                if response.status >= 400:
                    raise HTTPException("MCP message rejected")
                return
            if self.stream is not None and response.status == 202:
                events = self.stream
            elif response.headers.get_content_type() == "text/event-stream":
                events = _events(response)
            else:
                events = iter([("message", response.read().decode("utf-8"))])

            for kind, data in events:
                if kind != "message" or not data.strip():
                    continue
                message = json.loads(data)
                if not isinstance(message, dict) or message.get("jsonrpc") != "2.0":
                    raise HTTPException("Invalid JSON-RPC response")
                if "method" in message:
                    yield message
                    continue
                if message.get("id") != request["id"] or not (
                    "result" in message or "error" in message
                ):
                    raise HTTPException("Unexpected JSON-RPC response")
                if initialize and isinstance(message.get("result"), dict):
                    version = message["result"].get("protocolVersion")
                    if isinstance(version, str):
                        self.headers["MCP-Protocol-Version"] = version
                yield message
                return
            raise HTTPException("Missing MCP response")
