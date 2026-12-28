"""Line-oriented MCP proxy. Run python -m evaltrace.mcp_proxy --help for usage."""

import argparse
import json
import os
import subprocess
import sys
from collections import deque
from collections.abc import Sequence
from contextlib import ExitStack, suppress
from http.client import HTTPException
from pathlib import Path
from queue import Queue
from threading import Thread
from time import perf_counter_ns
from typing import Any, BinaryIO, get_args

import yaml

from . import replayer
from ._mcp_rpc import InvalidMessage, decode, negotiated_version
from .mcp_http import HTTPTransport
from .policy import project_policy
from .privacy import Redactor, fingerprint_key, snapshot_arguments
from .schema import (
    Cassette,
    MCPInteraction,
    MCPMethod,
    ToolCallEvent,
    load_json,
    save_json,
)


def _write(stream: BinaryIO, line: bytes) -> None:
    stream.write(line)
    stream.flush()


def _error(message: str, code: int = -32000) -> dict[str, Any]:
    return {"error": {"code": code, "message": message}}


class MissingLifecycleError(ValueError):
    """Offline discovery requires a cassette recorded with lifecycle exchanges."""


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
        self.discovery_pending: dict[str | int, MCPInteraction] = {}
        cassette = load_json(replay_path) if replay_path is not None else None
        self.hide_details = replayer._hide_call_details(cassette, self.key)
        self.remaining = deque(cassette.events) if cassette is not None else None
        self.interactions = cassette.mcp_interactions if cassette is not None else []

    def save(self) -> None:
        if self.recording is None or self.record_path is None:
            return
        # Incomplete requests have no recorded outcome to replay.
        unfinished = {event.id for event, _ in self.pending.values()}
        self.recording.events = [
            event for event in self.recording.events if event.id not in unfinished
        ]
        incomplete = {id(item) for item in self.discovery_pending.values()}
        self.recording.mcp_interactions = [
            item
            for item in self.recording.mcp_interactions
            if id(item) not in incomplete
        ]
        save_json(self.recording, self.record_path)

    def discovery(self, method: str, params: dict[str, Any]) -> dict[str, Any]:
        if method == "ping":
            return {"result": {}}
        # Client identity, progress tokens and RPC IDs can change across sessions.
        cursor = self.safe.clean(params.get("cursor"))
        for item in self.interactions:
            if item.method == method and item.params.get("cursor") == cursor:
                if item.error is not None:
                    return {"error": item.error}
                return {"result": item.result}
        return _error("Method or discovery page not recorded in cassette", -32601)

    def request(
        self, request: dict[str, Any], *, offline: bool = False
    ) -> bytes | None:
        """Return bytes for local handling (empty for silence), None to forward."""
        if (
            self.remaining is not None
            and request.get("method") == "tools/call"
            and "id" not in request
        ):
            # A notification cannot get a reply and must never reach a live tool.
            return b""
        if "id" not in request or (self.recording is None and self.remaining is None):
            return None
        rpc_id = request["id"]
        method = request.get("method")
        params = request.get("params")
        if not isinstance(params, dict):
            params = {}
        if method != "tools/call":
            if (
                self.recording is not None
                and method in get_args(MCPMethod)
                and type(rpc_id) in (str, int)
            ):
                item = MCPInteraction(method=method, params=self.safe.clean(params))
                self.recording.mcp_interactions.append(item)
                self.discovery_pending[rpc_id] = item
            if not offline:
                return None
            reply = self.discovery(method, params)
            if method == "initialize":
                try:
                    negotiated_version(reply, "protocolVersion" in params)
                except InvalidMessage:
                    reply = _error("Invalid recorded MCP initialization response")
        else:
            reply = self._tool_request(rpc_id, params)
            if reply is None:
                return None
        return self.response({"jsonrpc": "2.0", "id": rpc_id, **reply})

    def _tool_request(
        self, rpc_id: int | str, params: dict[str, Any]
    ) -> dict[str, Any] | None:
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
            return _error("Invalid tools/call request", -32602)
        elif self.remaining is not None:
            return self._play(name, args, digest)
        if self.recording is not None:
            event = ToolCallEvent(
                id=str(len(self.recording.events) + 1),
                tool_name=self.safe.text(name),
                args=self.safe.clean(args),
                args_fingerprint=digest,
            )
            self.recording.events.append(event)
            self.pending[rpc_id] = event, perf_counter_ns()
        return None

    def _play(
        self, name: str, args: dict[str, Any], digest: str | None
    ) -> dict[str, Any]:
        if not self.remaining:
            return _error("Cassette mismatch: replay exhausted, no recorded call left")
        event = self.remaining[0]
        # Compare JSON rather than Python values so true and 1 remain distinct.
        # Older proxy recordings can still contain unmasked PII.
        expected = json.dumps(event.args, sort_keys=True)
        if event.tool_name not in (name, self.safe.text(name)) or (
            expected != json.dumps(args, sort_keys=True)
            and expected != json.dumps(self.safe.clean(args), sort_keys=True)
        ):
            if self.hide_details:
                return _error("Cassette mismatch: unexpected tool or arguments")
            return _error(
                f"Cassette mismatch: expected {self.safe.text(event.tool_name)} {self.safe.clean(event.args)}, "
                f"got {self.safe.text(name)} {self.safe.clean(args)}"
            )
        try:
            replayer.verify_fingerprint(
                event.args_fingerprint, digest, self.key, self.safe
            )
        except replayer.CassetteMismatchError as exc:
            return _error(f"Cassette mismatch: {exc}")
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

    def response(self, message: dict[str, Any], raw: bytes | None = None) -> bytes:
        if self.pending or self.discovery_pending:
            self._capture(message)
        if "error" in message:
            # Only return the error envelope. Never echo extra server fields
            # or unparsed bytes alongside a sanitized error.
            message = {
                "jsonrpc": "2.0",
                "id": message["id"],
                "error": self.safe.clean(message["error"]),
            }
            raw = None
        return raw or json.dumps(message, allow_nan=False).encode() + b"\n"

    def failure(self, rpc_id: int | str | None, reason: str) -> bytes:
        return self.response({"jsonrpc": "2.0", "id": rpc_id, **_error(reason)})

    def forward(self, line: bytes, *, offline: bool = False) -> dict[str, Any] | None:
        """Answer malformed or replayed calls locally before any upstream I/O."""
        if not line.strip():
            return None
        try:
            request = decode(line)
        except InvalidMessage:
            error = _error("Invalid Request", -32600)
        except (ValueError, RecursionError):
            error = _error("Parse error", -32700)
        else:
            reply = self.request(request, offline=offline)
            if reply is None:
                return request
            if reply:
                _write(sys.stdout.buffer, reply)
            return None
        _write(
            sys.stdout.buffer, self.response({"jsonrpc": "2.0", "id": None, **error})
        )
        return None

    def _capture(self, message: dict[str, Any]) -> None:
        rpc_id = message.get("id")
        if "method" in message or type(rpc_id) not in (str, int):
            return
        if "result" not in message and "error" not in message:
            return
        if item := self.discovery_pending.pop(rpc_id, None):
            if "error" in message:
                error = self.safe.clean(message["error"])
                item.error = (
                    error
                    if isinstance(error, dict)
                    else _error("Invalid server error")["error"]
                )
            else:
                item.result = self.safe.discovery_result(item.method, message["result"])
            return
        pending = self.pending.pop(rpc_id, None)
        if pending is None:
            return
        event, start = pending
        event.latency_ms = (perf_counter_ns() - start) / 1_000_000
        if "error" in message:
            event.error = json.dumps(self.safe.clean(message["error"]))
        else:
            event.result = self.safe.clean(message["result"])


def _pump(process: subprocess.Popen[bytes], session: _Session) -> None:
    assert process.stdin is not None and process.stdout is not None
    lines: Queue[tuple[bool, bytes]] = Queue()

    def read(stream: BinaryIO, from_server: bool) -> None:
        try:
            with stream:
                for line in stream:
                    lines.put((from_server, line))
        except OSError:
            pass  # Treat a closed pipe like EOF.
        finally:
            lines.put((from_server, b""))

    # Use a separate stdin handle so a server exit cannot strand Python's
    # standard input buffer lock in the background reader during shutdown.
    client = os.fdopen(os.dup(sys.stdin.fileno()), "rb")
    Thread(target=read, args=(client, False), daemon=True).start()
    Thread(target=read, args=(process.stdout, True), daemon=True).start()
    # Track passthrough requests too, without retaining their arguments.
    outstanding: dict[int | str, tuple[str, bool]] = {}

    def fail_pending(reason: str) -> None:
        for rpc_id in outstanding:
            _write(sys.stdout.buffer, session.failure(rpc_id, reason))
        outstanding.clear()

    while True:
        from_server, line = lines.get()
        if from_server:
            if not line:
                fail_pending("MCP server disconnected")
                return
            try:
                message = decode(line)
            except (ValueError, RecursionError):
                # Unparseable server output has no trustworthy correlation ID.
                fail_pending("Invalid MCP server response")
                continue
            if "method" not in message:
                rpc_id = message["id"]
                pending = outstanding.pop(rpc_id, None)
                if pending is None:
                    continue  # Unsolicited or stale response.
                method, offered_version = pending
                if method == "initialize":
                    try:
                        negotiated_version(message, required=offered_version)
                    except InvalidMessage:
                        _write(
                            sys.stdout.buffer,
                            session.failure(
                                rpc_id, "Invalid MCP initialization response"
                            ),
                        )
                        continue
            _write(sys.stdout.buffer, session.response(message, line))
        elif not line:
            with suppress(OSError):
                process.stdin.close()  # Keep draining responses after client EOF.
        elif (request := session.forward(line)) is not None:
            if "id" in request and "method" in request:
                outstanding[request["id"]] = (
                    request["method"],
                    "protocolVersion" in request.get("params", {}),
                )
            try:
                _write(process.stdin, line)
            except (OSError, ValueError):
                fail_pending("MCP server disconnected")
                return


def _client_pump(transport: HTTPTransport | None, session: _Session) -> None:
    for line in sys.stdin.buffer:
        request = session.forward(line, offline=transport is None)
        if request is None or transport is None:
            continue
        try:
            for message in transport.exchange(request, line):
                _write(sys.stdout.buffer, session.response(message))
        except (OSError, HTTPException, ValueError, RecursionError) as exc:
            # Keep server bodies, credentials and query strings out of diagnostics.
            if "id" in request and "method" in request:
                reason = (
                    "MCP HTTP request timed out"
                    if isinstance(exc, TimeoutError)
                    else "MCP HTTP request failed"
                )
                _write(sys.stdout.buffer, session.failure(request["id"], reason))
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
    if (command and url is not None) or (
        not command and url is None and replay_path is None
    ):
        raise ValueError("Provide either --url or a server command after --")
    session = _Session(record_path, replay_path)
    if not command and url is None:
        if not session.interactions:
            raise MissingLifecycleError(
                "No recorded MCP lifecycle data. Supply --url or a server command after -- for legacy replay."
            )
        _client_pump(None, session)
        return 0
    with ExitStack() as stack:
        if url is not None:
            transport = HTTPTransport(url, stack)
            stack.callback(session.save)
            _client_pump(transport, session)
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
            with suppress(OSError):
                process.stdin.close()
            try:
                process.wait(timeout=5)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait()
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
    try:
        return run_proxy(
            command,
            url=options.url,
            record_path=options.record_path,
            replay_path=options.replay_path,
        )
    except MissingLifecycleError as exc:
        parser.error(str(exc))
    except (OSError, ValueError, yaml.YAMLError):
        parser.error("Cannot run proxy. Check the server, cassette, and policy.")


if __name__ == "__main__":
    raise SystemExit(main())
