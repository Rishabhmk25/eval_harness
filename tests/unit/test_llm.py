"""Unit tests for T1.5 FakeLLM, provider config, normalization, drift, and retry policy."""

from __future__ import annotations

import random
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import pytest

from harness.llm import (
    ConfigError,
    FakeLLM,
    ModelDriftError,
    OpenAICompatibleLLM,
    PermanentLLMError,
    RetryPolicy,
    TransientLLMError,
    check_model_drift,
    load_provider_config,
    resolve_provider_api_key,
)
from harness.ratelimit import RateLimiter
from harness.types import Reply, Usage


@dataclass(frozen=True)
class _CallCtx:
    call_id: str
    request_seq: int


def _ok_raw(
    *,
    model: str = "qwen/qwen4-35b-a3b",
    revision: str | None = "rev-1",
    fingerprint: str | None = "fp-1",
    tool_calls: list[dict[str, Any]] | None = None,
    usage: dict[str, int] | None = None,
) -> dict[str, Any]:
    msg: dict[str, Any] = {"role": "assistant", "content": "ok"}
    if tool_calls is not None:
        msg["tool_calls"] = tool_calls
    raw: dict[str, Any] = {
        "model": model,
        "choices": [{"message": msg}],
    }
    if revision is not None:
        raw["revision"] = revision
    if fingerprint is not None:
        raw["system_fingerprint"] = fingerprint
    if usage is not None:
        raw["usage"] = usage
    return raw


def test_fake_llm_order_tool_ids_usage_and_typed_failure() -> None:
    r1 = Reply(
        message={
            "role": "assistant",
            "tool_calls": [{"id": "tc-1", "function": {"name": "read_file", "arguments": "{}"}}],
        },
        usage=Usage(prompt_tokens=10, completion_tokens=5, model_calls=1, upstream_requests=1),
    )
    fake = FakeLLM([r1, TransientLLMError("429", status_code=429)])

    first = fake.chat([{"role": "user", "content": "hi"}], [], _CallCtx("c1", 1))
    assert first.message["tool_calls"][0]["id"] == "tc-1"
    assert first.usage.prompt_tokens == 10
    assert fake.calls[0]["call_id"] == "c1"

    with pytest.raises(TransientLLMError, match="429"):
        fake.chat([{"role": "user", "content": "again"}], [], _CallCtx("c2", 2))


def test_provider_config_parsing_and_missing_secret_safety() -> None:
    cfg_path = Path("config/providers.yaml")
    env = {
        "NVIDIA_BASE_URL": "https://example.invalid/v1",
        "NVIDIA_RPM": "30",
    }
    cfg = load_provider_config(cfg_path, "nvidia", env=env)
    assert cfg.name == "nvidia"
    assert cfg.base_url == "https://example.invalid/v1"
    assert cfg.key_env == "NVIDIA_API_KEY"
    assert cfg.rpm == 30
    assert cfg.timeout_s == 90.0

    # Missing credential fails mentioning only the variable name.
    with pytest.raises(ConfigError, match="NVIDIA_API_KEY"):
        resolve_provider_api_key(cfg, env=env)

    # Dummy secret is resolved without appearing in ProviderConfig.
    secret = "sk-dummy-secret-value-never-log"
    assert resolve_provider_api_key(cfg, env={**env, "NVIDIA_API_KEY": secret}) == secret
    assert secret not in repr(cfg)

    # Unresolved placeholders fail fast.
    with pytest.raises(ConfigError, match="NVIDIA_BASE_URL"):
        load_provider_config(cfg_path, "nvidia", env={})

    # Invalid RPM fails.
    with pytest.raises(ConfigError, match="rpm"):
        load_provider_config(
            cfg_path,
            "nvidia",
            env={"NVIDIA_BASE_URL": "https://example.invalid/v1", "NVIDIA_RPM": "0"},
        )


def test_client_evidence_missing_fingerprint_revision_change_and_drift() -> None:
    responses = [
        _ok_raw(
            revision=None,
            fingerprint=None,
            usage={"prompt_tokens": 12, "completion_tokens": 3},
        ),
        _ok_raw(revision="rev-1", fingerprint="fp-1"),
        _ok_raw(revision="rev-2", fingerprint="fp-1"),
        _ok_raw(model="other/unexpected-model", revision="rev-2", fingerprint="fp-1"),
    ]
    llm = OpenAICompatibleLLM(
        model="qwen/qwen4-35b-a3b",
        attempt_key="att-1",
        transport=lambda _payload, _timeout: responses.pop(0),
    )

    rep1 = llm.chat([{"role": "user", "content": "1"}], [], _CallCtx("c1", 1))
    assert rep1.usage.prompt_tokens == 12
    assert llm.drift_events[-1].status == "revision_missing"

    llm.chat([{"role": "user", "content": "2"}], [], _CallCtx("c2", 2))
    assert llm.drift_events[-1].status == "ok"

    llm.chat([{"role": "user", "content": "3"}], [], _CallCtx("c3", 3))
    assert llm.drift_events[-1].status == "revision_changed"

    with pytest.raises(ModelDriftError, match="unexpected-model"):
        llm.chat([{"role": "user", "content": "4"}], [], _CallCtx("c4", 4))

    assert len(llm.call_evidence) == 4
    assert [e.transmission_index for e in llm.call_evidence] == [1, 1, 1, 1]

    # Direct check helper verifies missing usage stays None.
    assert (
        check_model_drift("qwen/qwen4-35b-a3b", llm.call_evidence[0]).status == "revision_missing"
    )


def test_retry_policy_recovery_exhaustion_permanent_and_deadline() -> None:
    sleeps: list[float] = []
    now = [0.0]

    def clock() -> float:
        return now[0]

    def sleep(dt: float) -> None:
        sleeps.append(dt)
        now[0] += dt

    # 1. Transient failure with Retry-After hint followed by recovery.
    attempts: list[int] = []

    def recover_transport(_payload: dict[str, Any], _timeout: float) -> dict[str, Any]:
        attempts.append(1)
        if len(attempts) == 1:
            raise TransientLLMError("rate limited", status_code=429, retry_after_s=1.5)
        return _ok_raw(revision="rev-1", fingerprint="fp-1")

    llm = OpenAICompatibleLLM(
        model="qwen/qwen4-35b-a3b",
        retry_policy=RetryPolicy(max_transport_attempts=4, base_delay_s=0.1, jitter_ratio=0.0),
        transport=recover_transport,
        clock=clock,
        sleep=sleep,
        rng=random.Random(0),
    )
    reply = llm.chat([{"role": "user", "content": "go"}], [], _CallCtx("c1", 1))
    assert reply.message["content"] == "ok"
    assert (reply.usage.model_calls, reply.usage.upstream_requests) == (1, 2)
    assert [e.transmission_index for e in llm.call_evidence] == [1, 2]
    assert sleeps == [1.5]

    # 2. Exhaustion stops at max_transport_attempts == 4.
    calls = [0]

    def always_500(_payload: dict[str, Any], _timeout: float) -> dict[str, Any]:
        calls[0] += 1
        raise TransientLLMError("server error", status_code=500)

    llm_fail = OpenAICompatibleLLM(
        model="qwen/qwen4-35b-a3b",
        retry_policy=RetryPolicy(max_transport_attempts=4, base_delay_s=0.1, jitter_ratio=0.0),
        transport=always_500,
        clock=clock,
        sleep=sleep,
    )
    with pytest.raises(TransientLLMError, match="server error"):
        llm_fail.chat([{"role": "user", "content": "go"}], [], _CallCtx("c2", 2))
    assert calls[0] == 4

    # 3. Permanent 400 error is never retried.
    perm_calls = [0]

    def always_400(_payload: dict[str, Any], _timeout: float) -> dict[str, Any]:
        perm_calls[0] += 1
        raise PermanentLLMError("bad request", status_code=400)

    llm_perm = OpenAICompatibleLLM(
        model="qwen/qwen4-35b-a3b",
        retry_policy=RetryPolicy(max_transport_attempts=4),
        transport=always_400,
        clock=clock,
        sleep=sleep,
    )
    with pytest.raises(PermanentLLMError, match="bad request"):
        llm_perm.chat([{"role": "user", "content": "go"}], [], _CallCtx("c3", 3))
    assert perm_calls[0] == 1

    # 4. Backoff exceeding remaining deadline aborts before sleeping.
    now[0] = 0.0
    llm_dl = OpenAICompatibleLLM(
        model="qwen/qwen4-35b-a3b",
        retry_policy=RetryPolicy(max_transport_attempts=4, base_delay_s=10.0, jitter_ratio=0.0),
        transport=always_500,
        clock=clock,
        sleep=sleep,
        deadline_monotonic=1.0,
    )
    with pytest.raises(TransientLLMError, match="deadline"):
        llm_dl.chat([{"role": "user", "content": "go"}], [], _CallCtx("c4", 4))


def test_every_retry_acquires_account_quota_before_transport() -> None:
    owner = RateLimiter(rpm=2, tpm=1000, clock=lambda: 0.0)
    holds = []

    def transport(payload: dict[str, Any], timeout: float) -> dict[str, Any]:
        assert payload["max_tokens"] == 100
        holds.append(owner.active_tokens)
        assert owner.active_requests == len(holds)
        if len(holds) == 1:
            raise TransientLLMError("uncertain transmission")
        return _ok_raw(usage={"prompt_tokens": 7, "completion_tokens": 5})

    client = OpenAICompatibleLLM(
        model="qwen/qwen4-35b-a3b",
        transport=transport,
        account_limiter=owner,
        max_output_tokens=100,
        sleep=lambda delay: None,
    )
    client.chat([], [], _CallCtx("c1", 1))
    assert len(holds) == 2
    assert holds[1] == 2 * holds[0]
    assert owner.active_tokens == holds[0] + 12
    assert owner.active_requests == 2


def test_deadline_after_admission_releases_unsent_reservation() -> None:
    owner = RateLimiter(rpm=1, tpm=1000, clock=lambda: 0.0)
    client = OpenAICompatibleLLM(
        model="fake",
        transport=lambda *_: pytest.fail("expired request reached the transport"),
        account_limiter=owner,
        max_output_tokens=100,
        clock=lambda: 1.0,
        deadline_monotonic=1.0,
    )
    with pytest.raises(TransientLLMError, match="Deadline expired"):
        client.chat([], [], _CallCtx("c1", 1))
    assert (owner.active_requests, owner.active_tokens) == (0, 0)


@pytest.mark.parametrize("reasoning", [None, 0, 7])
def test_capture_effective_output_limit_and_optional_reasoning_usage(reasoning):
    def send(body, timeout):
        assert body["max_tokens"] == 16384
        usage = {"prompt_tokens": 5, "completion_tokens": 7}
        if reasoning is not None:
            usage["completion_tokens_details"] = {"reasoning_tokens": reasoning}
        return {
            "choices": [{"message": {"content": None}, "finish_reason": "length"}],
            "usage": usage,
            "model": "fixture",
        }

    client = OpenAICompatibleLLM(model="fixture", transport=send, max_output_tokens=16384)
    reply = client.chat([], [], _CallCtx("one", 1))
    assert reply.evidence.output_limit == 16384
    assert reply.evidence.reasoning_tokens == reasoning
    assert reply.evidence.finish_reason == "length"
    assert reply.usage.completion_tokens == 7
