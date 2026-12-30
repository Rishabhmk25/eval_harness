"""Single-worker non-streaming ``POST /v1/chat/completions`` gateway (T4.1a)."""

from __future__ import annotations

import json
import uuid
from dataclasses import dataclass
from http.server import BaseHTTPRequestHandler, HTTPServer
from typing import Any

from harness.llm import LLMError
from harness.types import LLM, Reply

CHAT_COMPLETIONS_PATH = "/v1/chat/completions"


@dataclass(frozen=True)
class _GatewayCallContext:
    call_id: str
    request_seq: int


def format_chat_completion(
    reply: Reply,
    *,
    model: str,
    completion_id: str | None = None,
) -> dict[str, Any]:
    """Serialize a normalized ``Reply`` into an OpenAI-compatible chat completion JSON object."""
    prompt_tokens = reply.usage.prompt_tokens
    completion_tokens = reply.usage.completion_tokens
    total_tokens = (
        prompt_tokens + completion_tokens
        if (prompt_tokens is not None and completion_tokens is not None)
        else None
    )
    usage_payload: dict[str, int | None] = {
        "prompt_tokens": prompt_tokens,
        "completion_tokens": completion_tokens,
        "total_tokens": total_tokens,
    }
    return {
        "id": completion_id or f"chatcmpl-{uuid.uuid4().hex[:16]}",
        "object": "chat.completion",
        "model": (reply.evidence.returned_model if reply.evidence else None) or model,
        "choices": [
            {
                "index": 0,
                "message": dict(reply.message),
                "finish_reason": (
                    "tool_calls" if reply.message.get("tool_calls") else "stop"
                ),
            }
        ],
        "usage": usage_payload,
    }


def handle_chat_completion(
    llm: LLM,
    body: dict[str, Any],
    *,
    request_seq: int = 1,
    call_id: str | None = None,
) -> dict[str, Any]:
    """Invoke the shared ``LLM`` client for one non-streaming chat completion request."""
    if body.get("stream"):
        raise ValueError("Streaming responses are not supported by this gateway")
    messages = body.get("messages")
    if not isinstance(messages, list):
        raise ValueError("'messages' must be a list")
    tools = body.get("tools", [])
    if not isinstance(tools, list):
        raise ValueError("'tools' must be a list")
    model = str(body.get("model", ""))
    ctx = _GatewayCallContext(
        call_id=call_id or f"gw-{uuid.uuid4().hex[:12]}",
        request_seq=request_seq,
    )
    reply = llm.chat(messages, tools, ctx)
    return format_chat_completion(reply, model=model, completion_id=f"chatcmpl-{ctx.call_id}")


class GatewayServer(HTTPServer):
    """Single-worker HTTP server holding one shared ``LLM`` client."""

    def __init__(self, server_address: tuple[str, int], llm: LLM) -> None:
        self.llm = llm
        self._seq = 0
        super().__init__(server_address, _GatewayHandler)

    def next_seq(self) -> int:
        self._seq += 1
        return self._seq


class _GatewayHandler(BaseHTTPRequestHandler):
    server: GatewayServer

    def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
        return

    def _send_json(self, status: int, payload: dict[str, Any]) -> None:
        encoded = json.dumps(payload, allow_nan=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(encoded)))
        self.end_headers()
        self.wfile.write(encoded)

    def do_POST(self) -> None:  # noqa: N802
        if self.path != CHAT_COMPLETIONS_PATH:
            self._send_json(404, {"error": {"message": f"Unknown path {self.path!r}"}})
            return
        try:
            length = int(self.headers.get("Content-Length", "0"))
            raw = self.rfile.read(length)
            body = json.loads(raw.decode("utf-8"))
            if not isinstance(body, dict):
                raise ValueError("Request body must be a JSON object")
        except (ValueError, json.JSONDecodeError) as exc:
            self._send_json(400, {"error": {"message": str(exc)}})
            return

        try:
            result = handle_chat_completion(
                self.server.llm,
                body,
                request_seq=self.server.next_seq(),
            )
        except ValueError as exc:
            self._send_json(400, {"error": {"message": str(exc)}})
            return
        except LLMError as exc:
            status = exc.status_code or 502
            self._send_json(status, {"error": {"message": str(exc)}})
            return
        self._send_json(200, result)


def create_gateway_server(llm: LLM, *, host: str = "127.0.0.1", port: int = 0) -> GatewayServer:
    """Create a single-worker gateway server bound to ``(host, port)``."""
    return GatewayServer((host, port), llm)
