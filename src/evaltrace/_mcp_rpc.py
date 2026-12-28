"""Validation shared by line-oriented MCP and HTTP/SSE messages."""

import json
import math
import re
from typing import Any


class InvalidMessage(ValueError):
    """A JSON value that is not an MCP JSON-RPC message."""


def _invalid_number(value: str) -> None:
    raise ValueError("Invalid JSON number")


def _finite(value: str) -> float:
    number = float(value)
    if not math.isfinite(number):
        raise InvalidMessage
    return number


def decode(data: bytes | str) -> dict[str, Any]:
    """Distinguish syntax errors from invalid envelopes, including batch arrays."""
    if isinstance(data, bytes):
        data = data.decode("utf-8")
    obj = json.loads(data, parse_constant=_invalid_number, parse_float=_finite)
    if not isinstance(obj, dict) or obj.get("jsonrpc") != "2.0":
        raise InvalidMessage
    if "id" in obj and type(obj["id"]) not in (str, int):
        raise InvalidMessage
    if "method" in obj:
        method = obj["method"]
        if (
            not isinstance(method, str)
            or not method.strip()
            or "result" in obj
            or "error" in obj
        ):
            raise InvalidMessage
        params = obj.get("params", {})
        if not isinstance(params, dict):
            raise InvalidMessage
        if method == "tools/call" and (
            not isinstance(params.get("name"), str)
            or not params["name"].strip()
            or not isinstance(params.get("arguments", {}), dict)
        ):
            raise InvalidMessage
        if method == "initialize":
            _check_version(params)
    else:
        if "id" not in obj or ("result" in obj) == ("error" in obj):
            raise InvalidMessage
        if "error" in obj:
            error = obj["error"]
            if (
                not isinstance(error, dict)
                or type(error.get("code")) is not int
                or not isinstance(error.get("message"), str)
            ):
                raise InvalidMessage
    return obj


def _check_version(payload: dict[str, Any]) -> None:
    if "protocolVersion" in payload:
        version = payload["protocolVersion"]
        if not isinstance(version, str) or not re.fullmatch(
            r"[A-Za-z0-9._-]+", version
        ):
            raise InvalidMessage


def negotiated_version(message: dict[str, Any], required: bool) -> str | None:
    """The server can select a different version. Never invent one for replay."""
    if "error" in message:
        return None
    result = message.get("result")
    if not isinstance(result, dict) or (required and "protocolVersion" not in result):
        raise InvalidMessage
    _check_version(result)
    return result.get("protocolVersion")
