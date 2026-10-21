"""A scripted stand-in for the Anthropic Messages API, for tests that must not call it.

The agent under test is pointed at it with ANTHROPIC_BASE_URL. Each POST /v1/messages takes
the next scripted reply and records the request body and headers, so tests can check what
the real ChatAnthropic client actually sent.
"""

from __future__ import annotations

import itertools
import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any


def text(content: str) -> dict:
    return {"text": content}


def tool(name: str, **arguments: Any) -> dict:
    return {"tool": name, "input": arguments}


def error(status: int, times: int = 1) -> list[dict]:
    """`times` error replies in a row, for a call the SDK retries. Spread it into script()."""
    return [{"error": status}] * times


class FakeAnthropic:
    def __init__(self) -> None:
        self.requests: list[dict] = []
        self._script: list[dict] = []
        self._ids = itertools.count(1)
        self._lock = threading.Lock()
        fake = self

        class Handler(BaseHTTPRequestHandler):
            def do_POST(self) -> None:  # noqa: N802 - http.server API
                body = json.loads(self.rfile.read(int(self.headers.get("Content-Length", 0))) or b"{}")
                if self.path.rstrip("/").split("?")[0] != "/v1/messages":
                    return self._send(404, {"type": "error", "error": {"type": "not_found_error", "message": self.path}})
                status, payload = fake._respond(body, {k.lower(): v for k, v in self.headers.items()})
                self._send(status, payload)

            def _send(self, status: int, payload: dict) -> None:
                data = json.dumps(payload).encode()
                self.send_response(status)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

            def log_message(self, *args: Any) -> None:
                pass

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.port = self.server.server_address[1]
        self.url = f"http://127.0.0.1:{self.port}"
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def script(self, *replies: dict | list[dict]) -> None:
        """Queue replies, consumed one per request: text("..."), tool("name", arg=...) or
        error(status, times=n), which queues n error replies."""
        with self._lock:
            for reply in replies:
                self._script.extend(reply if isinstance(reply, list) else [reply])

    def reset(self) -> None:
        with self._lock:
            self.requests.clear()
            self._script.clear()

    @property
    def remaining(self) -> int:
        return len(self._script)

    def _respond(self, body: dict, headers: dict) -> tuple[int, dict]:
        with self._lock:
            self.requests.append({"body": body, "headers": headers})
            if not self._script:
                return 500, {"type": "error", "error": {"type": "api_error", "message": "fake: script exhausted"}}
            reply = self._script.pop(0)
        if "error" in reply:
            return reply["error"], {"type": "error", "error": {"type": "api_error", "message": "fake: scripted error"}}
        if "tool" in reply:
            content = [{"type": "tool_use", "id": f"toolu_fake_{next(self._ids)}", "name": reply["tool"],
                        "input": reply["input"]}]
            stop = "tool_use"
        else:
            content = [{"type": "text", "text": reply["text"]}]
            stop = "end_turn"
        return 200, {
            "id": f"msg_fake_{next(self._ids)}",
            "type": "message",
            "role": "assistant",
            "model": body.get("model", "fake"),
            "content": content,
            "stop_reason": stop,
            "stop_sequence": None,
            "usage": {"input_tokens": 100, "output_tokens": 20,
                      "cache_creation_input_tokens": 0, "cache_read_input_tokens": 0},
        }

    def close(self) -> None:
        self.server.shutdown()
