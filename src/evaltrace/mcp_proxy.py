"""Line-oriented MCP proxy. Run python -m evaltrace.mcp_proxy --help for usage."""

import argparse
import json
import os
import subprocess
import sys
from collections import deque
from collections.abc import Sequence
from pathlib import Path
from queue import Queue
from threading import Thread
from time import perf_counter_ns
from typing import Any, BinaryIO

from .policy import project_policy
from .recorder import redact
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
        self.patterns = (
            project_policy().patterns
            if record_path is not None or replay_path is not None
            else ()
        )
        self.recording = Cassette() if record_path is not None else None
        self.pending: dict[str | int, tuple[ToolCallEvent, int]] = {}
        self.remaining = (
            deque(load_json(replay_path).events) if replay_path is not None else None
        )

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
        args = redact(params.get("arguments", {}), patterns=self.patterns)
        if (
            not isinstance(name, str)
            or not isinstance(args, dict)
            or type(rpc_id) not in (str, int)
        ):
            if self.remaining is None:
                return None
            reply = _error("Invalid tools/call request", -32602)
        elif self.remaining is not None:
            reply = self._play(name, args)
        else:
            if self.recording is not None:
                event = ToolCallEvent(
                    id=str(len(self.recording.events) + 1), tool_name=name, args=args
                )
                self.recording.events.append(event)
                self.pending[rpc_id] = event, perf_counter_ns()
            return None
        return json.dumps({"jsonrpc": "2.0", "id": rpc_id, **reply}).encode() + b"\n"

    def _play(self, name: str, args: dict[str, Any]) -> dict[str, Any]:
        if not self.remaining:
            return _error(f"Cassette mismatch: no recorded call left for {name}")
        event = self.remaining[0]
        # Compare JSON rather than Python values so true and 1 remain distinct.
        if event.tool_name != name or json.dumps(
            event.args, sort_keys=True
        ) != json.dumps(args, sort_keys=True):
            return _error(
                f"Cassette mismatch: expected {event.tool_name} {event.args}, got {name} {args}"
            )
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

    def response(self, line: bytes) -> None:
        if not self.pending:
            return
        message = _message(line)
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
            session.response(line)
            _write(sys.stdout.buffer, line)
        elif not line:
            process.stdin.close()  # Keep draining responses after client EOF.
        elif (reply := session.request(line)) is not None:
            _write(sys.stdout.buffer, reply)
        else:
            _write(process.stdin, line)


def run_proxy(
    command: Sequence[str],
    *,
    record_path: str | Path | None = None,
    replay_path: str | Path | None = None,
) -> int:
    """Proxy stdio until server EOF and return the server's exit status."""
    if record_path is not None and replay_path is not None:
        raise ValueError("record_path and replay_path are mutually exclusive")
    session = _Session(record_path, replay_path)
    with subprocess.Popen(
        command, stdin=subprocess.PIPE, stdout=subprocess.PIPE
    ) as process:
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
            if session.recording is not None and record_path is not None:
                # Incomplete requests have no recorded outcome to replay.
                unfinished = {event.id for event, _ in session.pending.values()}
                session.recording.events = [
                    e for e in session.recording.events if e.id not in unfinished
                ]
                save_json(session.recording, record_path)
    return process.returncode


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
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
    if not command:
        parser.error("a server command is required")
    return run_proxy(
        command, record_path=options.record_path, replay_path=options.replay_path
    )


if __name__ == "__main__":
    raise SystemExit(main())
