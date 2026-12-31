"""Unit tests for T1.8 smoke entry point and hard ceilings."""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path
from unittest.mock import Mock

import pytest

from harness.llm import ConfigError, FakeLLM
from harness.ratelimit import AccountBusyError, live_account
from harness.smoke import (
    SMOKE_MAX_LOGICAL_CALLS,
    SMOKE_MAX_OUTPUT_TOKENS,
    SMOKE_MAX_TOTAL_TOKENS,
    SMOKE_MAX_TRANSMISSIONS,
    SmokeBudgetLimiter,
    SmokeGuardedLLM,
    SmokeLimitExceeded,
    main,
    run_smoke,
)
from harness.types import Reply, Usage


class _CallCtx:
    call_id = "c1"
    request_seq = 1


def test_smoke_help_and_missing_live_flag_send_zero_requests() -> None:
    proc = subprocess.run(
        [sys.executable, "-m", "harness.smoke", "--help"],
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc.returncode == 0
    assert "--live" in proc.stdout

    assert main([]) == 2

    with pytest.raises(ConfigError, match="--live"):
        run_smoke(task_key="practice/is_palindrome", live=False)


def test_smoke_limits_deny_fifth_transmission_and_excess_tokens() -> None:
    assert SMOKE_MAX_LOGICAL_CALLS == 4
    assert SMOKE_MAX_TRANSMISSIONS == 4
    assert SMOKE_MAX_OUTPUT_TOKENS == 1024
    assert SMOKE_MAX_TOTAL_TOKENS == 12_000

    limiter = SmokeBudgetLimiter()
    for _ in range(4):
        limiter.reserve_transmission()
    with pytest.raises(SmokeLimitExceeded, match="Transmission limit"):
        limiter.reserve_transmission()

    tok_limiter = SmokeBudgetLimiter()
    tok_limiter.reconcile(total_tokens=11_500)
    with pytest.raises(SmokeLimitExceeded, match="Token reservation"):
        tok_limiter.reserve_call(estimated_input_tokens=100)


def test_smoke_guarded_llm_with_fake_client() -> None:
    fake = FakeLLM(
        [
            Reply(
                message={"role": "assistant", "content": "ok"},
                usage=Usage(prompt_tokens=10, completion_tokens=5, model_calls=1),
            )
        ]
    )
    limiter = SmokeBudgetLimiter()
    guarded = SmokeGuardedLLM(fake, limiter)
    reply = guarded.chat([{"role": "user", "content": "hi"}], [], _CallCtx())
    assert reply.message["content"] == "ok"
    assert limiter.logical_calls == 1
    assert limiter.transmissions == 1
    assert limiter.spent_tokens == 15


def test_live_smoke_rejects_overlapping_account_before_dispatch(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    tasks_root = Path("tasks").resolve()
    monkeypatch.chdir(tmp_path)
    agent_factory = Mock()
    llm = Mock()
    with live_account("nvidia", rpm=10):
        with pytest.raises(AccountBusyError):
            run_smoke(
                task_key="practice/is_palindrome",
                live=True,
                llm=llm,
                tasks_root=tasks_root,
                agent_factory=agent_factory,
            )
    llm.chat.assert_not_called()
    agent_factory.assert_not_called()


def test_groq_smoke_persists_before_transport(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    config = Path("config/providers.yaml").resolve()
    tasks = Path("tasks").resolve()
    model = "openai/gpt-oss-20b"
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("GROQ_BASE_URL", "https://example.invalid")
    monkeypatch.setenv("GROQ_API_KEY", "test-only")
    snapshot = tmp_path / "cache/account-groq.daily.json"
    sent = []

    def transport(payload, timeout):
        bucket = json.loads(snapshot.read_text())["models"][model]
        tx_id, reserved = next(iter(bucket["holds"].items()))
        assert reserved > payload["max_tokens"] == 1024
        sent.append(tx_id)
        return {
            "model": model,
            "choices": [{"message": {"role": "assistant", "content": "done"}}],
            "usage": {"prompt_tokens": 5, "completion_tokens": 1},
        }

    def attempt(identity, task, task_dir, adapter, llm, *args, **kwargs):
        llm.chat([], [], _CallCtx())

    monkeypatch.setattr(
        "harness.llm.OpenAICompatibleLLM._build_default_transport", lambda _: transport
    )
    monkeypatch.setattr("harness.smoke.run_single_attempt", attempt)
    run_smoke(
        task_key="practice/is_palindrome",
        live=True,
        provider="groq",
        model=model,
        providers_config=config,
        tasks_root=tasks,
    )
    assert len(sent) == 1
    assert json.loads(snapshot.read_text())["models"][model] == {
        "holds": {},
        "settled": {sent[0]: 6},
    }


def test_retry_charges_count_toward_total_smoke_limit():
    from harness.llm import OpenAICompatibleLLM, TransientLLMError
    from harness.ratelimit import RateLimiter

    ok = {
        "model": "test",
        "choices": [{"message": {"content": "done"}}],
        "usage": {"prompt_tokens": 5, "completion_tokens": 6},
    }
    send = Mock(side_effect=[TransientLLMError("lost")] * 3 + [ok, ok])
    limiter = SmokeBudgetLimiter()
    account = RateLimiter(rpm=20)
    guard = SmokeGuardedLLM(
        OpenAICompatibleLLM(
            model="test",
            transport=send,
            sleep=lambda _: None,
            max_output_tokens=1024,
            account_limiter=account,
        ),
        limiter,
    )
    guard.chat([], [], _CallCtx())
    assert limiter.transmissions == 4 and limiter.spent_tokens == 11
    assert limiter.reserved_tokens > 3 * 1024
    with pytest.raises(SmokeLimitExceeded, match="Transmission"):
        guard.chat([], [], _CallCtx())
    assert send.call_count == account.active_requests == 4
