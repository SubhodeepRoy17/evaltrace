"""Log raw stdin and respond to pairs of tool requests in reverse order."""

import json
import sys

pending = None
with open(sys.argv[1], "wb") as log:
    for line in sys.stdin.buffer:
        log.write(line)
        log.flush()
        request = json.loads(line)
        method = request.get("method")
        if method == "notifications/initialized":
            print(
                '{"jsonrpc":"2.0", "method":"notifications/tools/list_changed"}',
                flush=True,
            )
            continue
        response = {"jsonrpc": "2.0", "id": request["id"]}
        if method == "initialize":
            response["result"] = {"protocolVersion": "2025-03-26", "capabilities": {}}
        elif method == "tools/list":
            response["result"] = {"tools": [{"name": "echo"}]}
        elif method == "tools/call":
            if request["params"]["name"] == "echo":
                response["result"] = {
                    "content": [{"type": "text", "text": "ok"}],
                    "token": "hidden",
                }
                pending = response
                continue
            response["error"] = {
                "code": -32602,
                "message": "bad input",
                "data": {"key": "x"},
            }
        print(json.dumps(response), flush=True)
        if method == "tools/call" and pending is not None:
            print(json.dumps(pending), flush=True)
            pending = None
