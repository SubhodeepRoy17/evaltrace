"""Line-oriented MCP proxy. Run python -m evaltrace.mcp_proxy --help for usage."""

import argparse
import json
import os
import subprocess
import sys
from collections import deque
from collections.abc import Sequence
from contextlib import ExitStack
from http.client import HTTPException
from pathlib import Path
from queue import Queue
from threading import Thread
from time import perf_counter_ns
from typing import Any, BinaryIO

import yaml

from .mcp_http import HTTPTransport
from .policy import project_policy
from .privacy import (
    Redactor,
    fingerprint_key,
    fingerprint_matches,
    redact,
    snapshot_arguments,
)
from .schema import Cassette, ToolCallEvent, load_json, save_json


def _message(line: bytes) -> dict[str, Any]:
    try:
        value = json.loads(line)
    except ValueError:
        return {}
    return value if isinstance(value, dict) else {}


def _write(stream: BinaryIO, line: bytes) -> None:
    stream.write(line)
    stream.flush()


def _error(message: str, code: int = -32000) -> dict[str, Any]:
    return {"error": {"code": code, "message": message}}


class _Session:
    def __init__(
        self, record_path: str | Path | None, replay_path: str | Path | None
    ) -> None:
        self.key = fingerprint_key()
        self.patterns = project_policy().patterns
        self.safe = Redactor(self.patterns)
        self.record_path = record_path
        self.recording = Cassette() if record_path is not None else None
        self.pending: dict[str | int, tuple[ToolCallEvent, int]] = {}
        self.remaining = (
            deque(load_json(replay_path).events) if replay_path is not None else None
        )

    def save(self) -> None:
        if self.recording is None or self.record_path is None:
            return
        # Incomplete requests have no recorded outcome to replay.
        unfinished = {event.id for event, _ in self.pending.values()}
        self.recording.events = [
            event for event in self.recording.events if event.id not in unfinished
        ]
        save_json(self.recording, self.record_path)

    def request(self, line: bytes) -> bytes | None:
        """Return a local reply, or None to forward the original bytes."""
        if self.recording is None and self.remaining is None:
            return None
        request = _message(line)
        if request.get("method") != "tools/call" or "id" not in request:
            return None
        rpc_id = request["id"]
        params = request.get("params")
        if not isinstance(params, dict):
            params = {}
        name = params.get("name")
        args, digest = snapshot_arguments(
            params.get("arguments", {}), self.patterns, self.key
        )
        if (
            not isinstance(name, str)
            or not isinstance(args, dict)
            or type(rpc_id) not in (str, int)
        ):
            if self.remaining is None:
                return None
            reply = _error("Invalid tools/call request", -32602)
        elif self.remaining is not None:
            reply = self._play(name, args, digest)
        else:
            if self.recording is not None:
                event = ToolCallEvent(
                    id=str(len(self.recording.events) + 1),
                    tool_name=name,
                    args=args,
                    args_fingerprint=digest,
                )
                self.recording.events.append(event)
                self.pending[rpc_id] = event, perf_counter_ns()
            return None
        if "error" in reply:
            reply["error"] = self.safe.clean(reply["error"])
        return json.dumps({"jsonrpc": "2.0", "id": rpc_id, **reply}).encode() + b"\n"

    def _play(
        self, name: str, args: dict[str, Any], digest: str | None
    ) -> dict[str, Any]:
        if not self.remaining:
            return _error(
                f"Cassette mismatch: no recorded call left for {self.safe.text(name)}"
            )
        event = self.remaining[0]
        # Compare JSON rather than Python values so true and 1 remain distinct.
        if event.tool_name != name or json.dumps(
            event.args, sort_keys=True
        ) != json.dumps(args, sort_keys=True):
            return _error(
                f"Cassette mismatch: expected {self.safe.text(event.tool_name)} {self.safe.clean(event.args)}, "
                f"got {self.safe.text(name)} {self.safe.clean(args)}"
            )
        if not fingerprint_matches(event.args_fingerprint, digest, self.key):
            return _error("Cassette mismatch: credential fingerprint mismatch")
        self.remaining.popleft()
        if event.error is None:
            return {"result": event.result}
        # Proxy recordings preserve the full JSON-RPC error in the string field.
        try:
            error = json.loads(event.error)
        except ValueError:
            return _error(event.error)
        if isinstance(error, dict) and "code" in error and "message" in error:
            return {"error": error}
        return _error(event.error)

    def response(self, line: bytes) -> bytes:
        message = _message(line)
        if self.pending:
            self._capture(message)
        if "error" in message:
            error = self.safe.clean(message["error"])
            if error != message["error"]:
                message["error"] = error
                return json.dumps(message).encode() + b"\n"
        return line

    def _capture(self, message: dict[str, Any]) -> None:
        rpc_id = message.get("id")
        if "method" in message or type(rpc_id) not in (str, int):
            return
        if "result" not in message and "error" not in message:
            return
        pending = self.pending.pop(rpc_id, None)
        if pending is None:
            return
        event, start = pending
        event.latency_ms = (perf_counter_ns() - start) / 1_000_000
        if "error" in message:
            event.error = json.dumps(redact(message["error"], patterns=self.patterns))
        else:
            event.result = redact(message["result"], patterns=self.patterns)


def _pump(process: subprocess.Popen[bytes], session: _Session) -> None:
    assert process.stdin is not None and process.stdout is not None
    lines: Queue[tuple[bool, bytes]] = Queue()

    def read(stream: BinaryIO, from_server: bool) -> None:
        try:
            with stream:
                for line in stream:
                    lines.put((from_server, line))
        finally:
            lines.put((from_server, b""))

    # Use a separate stdin handle so a server exit cannot strand Python's
    # standard input buffer lock in the background reader during shutdown.
    client = os.fdopen(os.dup(sys.stdin.fileno()), "rb")
    Thread(target=read, args=(client, False), daemon=True).start()
    Thread(target=read, args=(process.stdout, True), daemon=True).start()
    while True:
        from_server, line = lines.get()
        if from_server:
            if not line:
                return
            _write(sys.stdout.buffer, session.response(line))
        elif not line:
            process.stdin.close()  # Keep draining responses after client EOF.
        elif (reply := session.request(line)) is not None:
            _write(sys.stdout.buffer, reply)
        else:
            _write(process.stdin, line)


def _http_pump(transport: HTTPTransport, session: _Session) -> None:
    for line in sys.stdin.buffer:
        if not line.strip():
            continue
        request = _message(line)
        if not request or ("id" in request and type(request["id"]) not in (str, int)):
            _write(
                sys.stdout.buffer,
                b'{"jsonrpc":"2.0","id":null,"error":{"code":-32700,"message":"Invalid JSON-RPC message"}}\n',
            )
            continue
        if (
            session.remaining is not None
            and request.get("method") == "tools/call"
            and "id" not in request
        ):
            continue
        if (reply := session.request(line)) is not None:
            _write(sys.stdout.buffer, reply)
            continue
        try:
            for message in transport.exchange(request, line):
                response = json.dumps(message, allow_nan=False).encode() + b"\n"
                _write(sys.stdout.buffer, session.response(response))
        except (OSError, HTTPException, ValueError):
            # Keep server bodies, credentials and query strings out of diagnostics.
            if "id" in request and "method" in request:
                error = {
                    "jsonrpc": "2.0",
                    "id": request["id"],
                    **_error("MCP HTTP request failed"),
                }
                response = json.dumps(error).encode() + b"\n"
                _write(sys.stdout.buffer, session.response(response))
            else:
                print("MCP HTTP notification or response failed", file=sys.stderr)


def run_proxy(
    command: Sequence[str] = (),
    *,
    url: str | None = None,
    record_path: str | Path | None = None,
    replay_path: str | Path | None = None,
) -> int:
    """Bridge client stdio to a local process or an HTTP MCP endpoint."""
    if record_path is not None and replay_path is not None:
        raise ValueError("record_path and replay_path are mutually exclusive")
    if bool(command) == (url is not None):
        raise ValueError("Provide either --url or a server command after --")
    session = _Session(record_path, replay_path)
    with ExitStack() as stack:
        if url is not None:
            transport = HTTPTransport(url, stack)
            stack.callback(session.save)
            _http_pump(transport, session)
            return 0

        env = os.environ.copy()
        env.pop("EVALTRACE_FINGERPRINT_KEY", None)
        process = stack.enter_context(
            subprocess.Popen(
                command, stdin=subprocess.PIPE, stdout=subprocess.PIPE, env=env
            )
        )
        stack.callback(session.save)
        assert process.stdin is not None
        try:
            _pump(process, session)
        finally:
            if not process.stdin.closed:
                process.stdin.close()
            try:
                process.wait(timeout=5)
            except subprocess.TimeoutExpired:
                process.kill()
    return process.returncode


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--url")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--record-path", type=Path)
    mode.add_argument("--replay-path", type=Path)
    parser.add_argument(
        "command", nargs=argparse.REMAINDER, help="-- SERVER [ARGS ...]"
    )
    options = parser.parse_args()
    command = options.command
    if command[:1] == ["--"]:
        command = command[1:]
    if bool(command) == (options.url is not None):
        parser.error("Provide either --url or a server command after --")
    try:
        return run_proxy(
            command,
            url=options.url,
            record_path=options.record_path,
            replay_path=options.replay_path,
        )
    except (OSError, ValueError, yaml.YAMLError):
        parser.error("Cannot run proxy. Check the server, cassette, and policy.")


if __name__ == "__main__":
    raise SystemExit(main())
