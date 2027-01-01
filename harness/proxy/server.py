"""Single-worker non-streaming ``POST /v1/chat/completions`` gateway (T4.1a–d)."""

from __future__ import annotations

import json
import math
import time
import uuid
from collections.abc import Callable
from dataclasses import dataclass
from http.server import BaseHTTPRequestHandler, HTTPServer
from typing import Any
from urllib.parse import urlsplit

from harness.artifacts import ReplayError
from harness.budgets import AttemptLimitExceeded, RecoveryError, RunCeilingExceeded
from harness.llm import FakeLLM, LLMError, OpenAICompatibleLLM
from harness.proxy.accounting import GatewayAccounting
from harness.proxy.identity import AttemptCredentials, CredentialError
from harness.ratelimit import DailyQuotaExceeded
from harness.types import LLM, Reply

CHAT_COMPLETIONS_PATH = "/v1/chat/completions"


def _sampling(name: str, value: Any) -> None:
    if name == "seed":
        valid = type(value) is int
    elif type(value) in (float, int):
        valid = 0 <= value <= 2 if name == "temperature" else 0 < value <= 1
    else:
        valid = False
    if not valid:
        raise ValueError(f"Invalid {name}")


@dataclass(frozen=True)
class RequestPolicy:
    model: str
    upstream: str | None = None
    temperature: float | None = None
    top_p: float | None = None
    seed: int | None = None
    max_bytes: int = 1024 * 1024

    def __post_init__(self) -> None:
        if not self.model.strip() or type(self.max_bytes) is not int or self.max_bytes < 1:
            raise ValueError("Invalid model or request size limit")
        for name, value in self.sampling.items():
            _sampling(name, value)
        if self.upstream is not None:
            url = urlsplit(self.upstream)
            if (
                url.scheme != "https"
                or not url.hostname
                or url.username is not None
                or url.query
                or url.fragment
                or url.port == 0
            ):
                raise ValueError("Invalid configured upstream")

    @property
    def sampling(self) -> dict[str, float]:
        return {
            name: value
            for name in ("temperature", "top_p", "seed")
            if (value := getattr(self, name)) is not None
        }

    def check_client(self, llm: LLM) -> None:
        if isinstance(llm, FakeLLM) and self.upstream is None:
            return
        if (
            isinstance(llm, OpenAICompatibleLLM)
            and self.upstream
            and llm.gateway_settings == (self.model, self.upstream, self.sampling)
        ):
            return
        raise ValueError("Gateway policy does not match configured upstream")

    def validate(self, body: dict[str, Any]) -> None:
        allowed = {"model", "messages", "tools", "stream", *self.sampling}
        if body.keys() - allowed or body.get("model") != self.model:
            raise ValueError("Unsupported request field or model")
        if body.get("stream", False) is not False:
            raise ValueError("Streaming responses are not supported by this gateway")
        for name, value in self.sampling.items():
            if name in body:
                _sampling(name, body[name])
                if body[name] != value:
                    raise ValueError("Sampling override forbidden")
        messages = body.get("messages")
        if not isinstance(messages, list) or not messages:
            raise ValueError("Expected a nonempty messages list")
        for msg in messages:
            if not isinstance(msg, dict) or msg.keys() - {
                "role",
                "content",
                "name",
                "tool_call_id",
                "tool_calls",
            }:
                raise ValueError("Invalid message fields")
            role = msg.get("role")
            if role not in ("user", "system", "assistant", "tool"):
                raise ValueError("Invalid message role")
            if "name" in msg and not isinstance(msg["name"], str):
                raise ValueError("Invalid message name")
            if role != "tool" and "tool_call_id" in msg:
                raise ValueError("Unexpected tool call ID")
            calls = msg.get("tool_calls", [])
            if not isinstance(calls, list) or (calls and role != "assistant"):
                raise ValueError("Invalid tool calls")
            if not isinstance(msg.get("content"), str) and not (
                calls and msg.get("content") is None
            ):
                raise ValueError("Invalid message content")
            if role == "tool" and not isinstance(msg.get("tool_call_id"), str):
                raise ValueError("Missing tool call ID")
            for call in calls:
                _function(call, call=True)
        tools = body.get("tools", [])
        if not isinstance(tools, list):
            raise ValueError("Expected a tools list")
        for tool in tools:
            _function(tool, call=False)


def _function(item: Any, *, call: bool) -> None:
    allowed = {"type", "function", "id"} if call else {"type", "function"}
    if not isinstance(item, dict) or item.keys() - allowed or item.get("type") != "function":
        raise ValueError("Invalid function tool")
    fn = item.get("function")
    fields = {"name", "arguments"} if call else {"name", "description", "parameters", "strict"}
    if not isinstance(fn, dict) or fn.keys() - fields or not isinstance(fn.get("name"), str):
        raise ValueError("Invalid function fields")
    if call and (not isinstance(item.get("id"), str) or not isinstance(fn.get("arguments"), str)):
        raise ValueError("Invalid tool call")
    if not call and (
        not isinstance(fn.get("description", ""), str)
        or not isinstance(fn.get("strict", False), bool)
    ):
        raise ValueError("Invalid tool definition")
    if not call and not isinstance(fn.get("parameters", {}), dict):
        raise ValueError("Invalid tool schema")


def _unique_object(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    obj = dict(pairs)
    if len(obj) != len(pairs):
        raise ValueError("Duplicate JSON field")
    return obj


def _number(raw: str) -> float:
    value = float(raw)
    if not math.isfinite(value):
        raise ValueError("Non-finite JSON number")
    return value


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
                    (reply.evidence.finish_reason if reply.evidence else None)
                    or ("tool_calls" if reply.message.get("tool_calls") else "stop")
                ),
            }
        ],
        "usage": usage_payload,
    }


def handle_chat_completion(
    llm: LLM,
    body: dict[str, Any],
    *,
    policy: RequestPolicy | None = None,
    credentials: AttemptCredentials,
    authorization: str,
    peer_ip: str,
    claimed_attempt: str | None = None,
    replay: bool = False,
) -> dict[str, Any]:
    """Invoke the shared ``LLM`` client for one non-streaming chat completion request."""
    policy = policy or RequestPolicy("scripted-v1")
    if not replay:
        policy.check_client(llm)
    policy.validate(body)
    messages = body["messages"]
    tools = body.get("tools", [])
    model = policy.model
    ctx = credentials.authorize(authorization, peer_ip, claimed_attempt)
    reply = llm.chat(messages, tools, ctx)
    return format_chat_completion(reply, model=model, completion_id=f"chatcmpl-{ctx.call_id}")


class GatewayServer(HTTPServer):
    """Single-worker HTTP server holding one shared ``LLM`` client."""

    def __init__(
        self,
        server_address: tuple[str, int],
        llm: LLM | GatewayAccounting,
        *,
        policy: RequestPolicy | None = None,
        clock: Callable[[], float] = time.monotonic,
        replay: bool = False,
    ) -> None:
        self.policy = policy or RequestPolicy("scripted-v1")
        if replay:
            if self.policy.upstream is not None:
                raise ValueError("Offline replay gateway must not configure an upstream URL")
            if isinstance(llm, GatewayAccounting):
                raise ValueError("Offline replay gateway cannot attach a live gateway account")
            if isinstance(llm, OpenAICompatibleLLM) and llm.uses_provider_transport:
                raise ValueError("Offline replay gateway cannot use a live provider transport")
            resolved_llm: LLM = llm
        elif isinstance(llm, GatewayAccounting):
            resolved_llm = llm.client(self.policy.sampling)
            self.policy.check_client(resolved_llm)
        elif isinstance(llm, OpenAICompatibleLLM) and llm.uses_provider_transport:
            raise ValueError("Provider inference requires a gateway account")
        else:
            resolved_llm = llm
            self.policy.check_client(resolved_llm)
        self._replay = replay
        self.llm: LLM = resolved_llm
        self.credentials = AttemptCredentials(
            clock=clock,
            register=llm.journal.register if isinstance(llm, GatewayAccounting) else None,
        )
        super().__init__(server_address, _GatewayHandler)


class _GatewayHandler(BaseHTTPRequestHandler):
    server: GatewayServer

    # Bound incomplete body reads on the single worker.
    timeout = 30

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
            lengths = self.headers.get_all("Content-Length", [])
            if (
                len(lengths) != 1
                or not lengths[0].isascii()
                or not lengths[0].isdecimal()
                or "Transfer-Encoding" in self.headers
            ):
                raise ValueError("Invalid request framing")
            length = int(lengths[0])
            if length > self.server.policy.max_bytes:
                self._send_json(413, {"error": {"message": "Request too large"}})
                return
            raw = self.rfile.read(length)
            if len(raw) != length:
                raise ValueError("Incomplete request")
            body = json.loads(
                raw.decode("utf-8"),
                object_pairs_hook=_unique_object,
                parse_constant=_number,
                parse_float=_number,
            )
            if not isinstance(body, dict):
                raise ValueError("Request body must be a JSON object")
        except TimeoutError:
            self._send_json(408, {"error": {"message": "Request timed out"}})
            return
        except (ValueError, RecursionError) as exc:
            self._send_json(400, {"error": {"message": str(exc)}})
            return

        try:
            auth = self.headers.get_all("Authorization", [])
            claims = self.headers.get_all("X-Attempt-Key", [])
            if len(auth) != 1 or len(claims) > 1:
                raise CredentialError
            result = handle_chat_completion(
                self.server.llm,
                body,
                policy=self.server.policy,
                credentials=self.server.credentials,
                authorization=auth[0],
                peer_ip=self.client_address[0],
                claimed_attempt=claims[0] if claims else None,
                replay=self.server._replay,
            )
        except CredentialError:
            self._send_json(401, {"error": {"message": "Invalid attempt credential"}})
            return
        except ValueError as exc:
            self._send_json(400, {"error": {"message": str(exc)}})
            return
        except ReplayError as exc:
            self._send_json(
                409,
                {"error": {"type": "replay_divergence", "message": str(exc)}},
            )
            return
        except AttemptLimitExceeded as exc:
            self._send_json(429, {"error": {"type": "limit_exceeded", "message": str(exc)}})
            return
        except (RunCeilingExceeded, DailyQuotaExceeded):
            self._send_json(429, {"error": {"message": "Shared quota exhausted"}})
            return
        except (RecoveryError, OSError):
            self._send_json(503, {"error": {"message": "Gateway accounting unavailable"}})
            return
        except LLMError as exc:
            status = exc.status_code or 502
            self._send_json(status, {"error": {"message": str(exc)}})
            return
        self._send_json(200, result)


def create_gateway_server(
    llm: LLM | GatewayAccounting,
    *,
    policy: RequestPolicy | None = None,
    host: str = "127.0.0.1",
    port: int = 0,
    clock: Callable[[], float] = time.monotonic,
) -> GatewayServer:
    """Create a single-worker gateway server bound to ``(host, port)``."""
    return GatewayServer((host, port), llm, policy=policy, clock=clock)


def create_replay_gateway_server(
    replay_llm: LLM,
    *,
    policy: RequestPolicy | None = None,
    host: str = "127.0.0.1",
    port: int = 0,
    clock: Callable[[], float] = time.monotonic,
) -> GatewayServer:
    """Create an offline gateway server that routes requests strictly to recorded replies."""
    effective_policy = policy or RequestPolicy("scripted-v1")
    return GatewayServer(
        (host, port),
        replay_llm,
        policy=effective_policy,
        clock=clock,
        replay=True,
    )
