"""Unit tests for T2.2.5 simulated replay bypass before the rate limiter."""

from __future__ import annotations

import pytest

from harness.ratelimit import RateLimiter, call_with_replay_bypass


class _FakeClock:
    def __init__(self) -> None:
        self.now = 0.0
        self.sleeps: list[float] = []

    def clock(self) -> float:
        return self.now

    def sleep(self, dt: float) -> None:
        self.sleeps.append(dt)
        self.now += dt


def test_simulated_replay_hit_bypasses_limiter_and_upstream() -> None:
    fc = _FakeClock()
    limiter = RateLimiter(rpm=1, tpm=100, clock=fc.clock, sleep=fc.sleep)
    # Spend the entire minute allowance first so any limiter access would have to sleep 60s.
    limiter.acquire(estimated_input_tokens=100, max_output_tokens=0)
    assert limiter.active_requests == 1
    assert limiter.active_tokens == 100

    upstream_calls = 0

    def upstream() -> dict[str, object]:
        nonlocal upstream_calls
        upstream_calls += 1
        return {"ok": True}

    result, from_replay = call_with_replay_bypass(
        replay_hit={"cached": True},
        limiter=limiter,
        dispatch=upstream,
        estimated_input_tokens=50,
        max_output_tokens=50,
    )
    assert result == {"cached": True}
    assert from_replay is True
    assert upstream_calls == 0
    assert fc.sleeps == []
    assert limiter.active_requests == 1
    assert limiter.active_tokens == 100


def test_replay_miss_uses_limiter_and_reconciles() -> None:
    fc = _FakeClock()
    limiter = RateLimiter(rpm=2, tpm=200, clock=fc.clock, sleep=fc.sleep)

    result, from_replay = call_with_replay_bypass(
        replay_hit=None,
        limiter=limiter,
        dispatch=lambda: {"usage": 60},
        estimated_input_tokens=50,
        max_output_tokens=100,
        actual_tokens_fn=lambda resp: int(resp["usage"]),  # type: ignore[index]
    )
    assert result == {"usage": 60}
    assert from_replay is False
    assert limiter.active_requests == 1
    assert limiter.active_tokens == 60
    assert fc.sleeps == []


def test_replay_hit_does_not_raise_on_oversized_request() -> None:
    fc = _FakeClock()
    limiter = RateLimiter(rpm=1, tpm=10, clock=fc.clock, sleep=fc.sleep)
    result, from_replay = call_with_replay_bypass(
        replay_hit={"cached": True},
        limiter=limiter,
        dispatch=lambda: pytest.fail("upstream must not be called"),
        estimated_input_tokens=9999,
        max_output_tokens=9999,
    )
    assert from_replay is True
    assert result == {"cached": True}
