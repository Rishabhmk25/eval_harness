"""Unit tests for T4.1a non-streaming POST /v1/chat/completions gateway protocol."""

from __future__ import annotations

import json
import threading
import urllib.request

from harness.llm import FakeLLM
from harness.proxy.server import CHAT_COMPLETIONS_PATH, create_gateway_server
from harness.runner import AttemptIdentity
from harness.types import CallEvidence, Reply, Usage


def test_gateway_preserves_tool_call_ids_and_usage() -> None:
    scripted = Reply(
        message={
            "role": "assistant",
            "content": None,
            "tool_calls": [
                {
                    "id": "call-abc-123",
                    "type": "function",
                    "function": {"name": "read_file", "arguments": '{"path":"solution.py"}'},
                }
            ],
        },
        usage=Usage(prompt_tokens=42, completion_tokens=18, model_calls=1, upstream_requests=1),
        evidence=CallEvidence(
            attempt_key="att-1",
            call_id="c-1",
            transmission_index=1,
            requested_model="scripted-v1",
            returned_model="scripted-v1",
        ),
    )
    server = create_gateway_server(FakeLLM([scripted]))
    token = server.credentials.issue(AttemptIdentity("run", "react", "practice/task", 0, 1))
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        host, port = server.server_address[:2]
        url = f"http://{host}:{port}{CHAT_COMPLETIONS_PATH}"
        payload = json.dumps(
            {
                "model": "scripted-v1",
                "messages": [{"role": "user", "content": "hi"}],
                "tools": [],
            }
        ).encode("utf-8")
        req = urllib.request.Request(
            url,
            data=payload,
            headers={"Content-Type": "application/json", "Authorization": f"Bearer {token}"},
            method="POST",
        )
        with urllib.request.urlopen(req, timeout=5) as resp:
            assert resp.status == 200
            data = json.loads(resp.read().decode("utf-8"))
        assert data["object"] == "chat.completion"
        assert data["model"] == "scripted-v1"
        choice = data["choices"][0]
        assert choice["finish_reason"] == "tool_calls"
        assert choice["message"]["tool_calls"][0]["id"] == "call-abc-123"
        assert data["usage"] == {
            "prompt_tokens": 42,
            "completion_tokens": 18,
            "total_tokens": 60,
        }
    finally:
        server.shutdown()
        server.server_close()
