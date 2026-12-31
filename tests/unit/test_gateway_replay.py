"""Unit tests for T4.1e offline replay routing in the inference gateway."""

from __future__ import annotations

import json
import threading
import urllib.error
import urllib.request
from typing import Any

import pytest

from harness.artifacts import ReplayError
from harness.proxy.server import (
    CHAT_COMPLETIONS_PATH,
    RequestPolicy,
    create_replay_gateway_server,
)
from harness.runner import AttemptIdentity
from harness.types import CallContext, Reply, Usage


class _StubReplayLLM:
    def __init__(self, entries: dict[int, Reply], upstream_guard: Any) -> None:
        self._entries = entries
        self._upstream_guard = upstream_guard

    def chat(
        self,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]],
        ctx: CallContext,
    ) -> Reply:
        entry = self._entries.get(ctx.request_seq)
        if entry is None:
            raise ReplayError(ctx.request_seq, "missing recorded response")
        return entry


def test_replay_gateway_serves_hit_and_diverges_on_miss_without_upstream() -> None:
    def forbid_upstream() -> None:
        raise AssertionError("upstream must never be called during offline replay")

    recorded = Reply(
        message={"role": "assistant", "content": "replayed answer"},
        usage=Usage(
            prompt_tokens=15,
            completion_tokens=7,
            model_calls=1,
            upstream_requests=0,
            replay_hits=1,
        ),
    )
    policy = RequestPolicy(model="scripted-v1")
    replay_llm = _StubReplayLLM({1: recorded}, forbid_upstream)
    server = create_replay_gateway_server(replay_llm, policy=policy)
    identity = AttemptIdentity("run-r", "react", "practice/is_palindrome", 0, 1)
    token = server.credentials.issue(identity, peer_ip="127.0.0.1")

    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        host, port = server.server_address[:2]
        url = f"http://{host}:{port}{CHAT_COMPLETIONS_PATH}"
        body = json.dumps(
            {
                "model": "scripted-v1",
                "messages": [{"role": "user", "content": "hello"}],
            }
        ).encode("utf-8")

        def post() -> tuple[int, dict[str, Any]]:
            req = urllib.request.Request(
                url,
                data=body,
                headers={
                    "Content-Type": "application/json",
                    "Authorization": f"Bearer {token}",
                },
                method="POST",
            )
            try:
                with urllib.request.urlopen(req, timeout=5) as resp:
                    return resp.status, json.loads(resp.read().decode("utf-8"))
            except urllib.error.HTTPError as err:
                return err.code, json.loads(err.read().decode("utf-8"))

        # First request hits recorded entry #1.
        status1, data1 = post()
        assert status1 == 200
        assert data1["choices"][0]["message"]["content"] == "replayed answer"
        assert data1["usage"] == {
            "prompt_tokens": 15,
            "completion_tokens": 7,
            "total_tokens": 22,
        }

        # Second request misses entry #2 -> 409 replay_divergence, zero upstream calls.
        status2, data2 = post()
        assert status2 == 409
        assert data2["error"]["type"] == "replay_divergence"
        assert "missing recorded response" in data2["error"]["message"]
    finally:
        server.shutdown()
        server.server_close()


def test_replay_gateway_rejects_upstream_url() -> None:
    policy = RequestPolicy(model="scripted-v1", upstream="https://example.invalid/v1")
    with pytest.raises(ValueError, match="upstream"):
        create_replay_gateway_server(
            _StubReplayLLM({}, lambda: None),
            policy=policy,
        )
