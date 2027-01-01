"""Account quotas, concurrent admission and exclusive live ownership."""

from __future__ import annotations

import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from threading import Barrier, Event

import pytest

from harness.llm import load_provider_config
from harness.ratelimit import (
    AccountBusyError,
    QuotaError,
    RateLimiter,
    RequestTooLargeError,
    live_account,
)


class _FakeClock:
    def __init__(self, start: float = 0.0) -> None:
        self.now = start
        self.sleeps: list[float] = []

    def clock(self) -> float:
        return self.now

    def sleep(self, dt: float) -> None:
        self.sleeps.append(dt)
        self.now += dt


def test_rpm_enforces_wait_after_minute_allowance_spent() -> None:
    fc = _FakeClock()
    limiter = RateLimiter(rpm=2, window_s=60.0, clock=fc.clock, sleep=fc.sleep)

    limiter.acquire()
    fc.now = 10.0
    limiter.acquire()
    assert fc.sleeps == []

    # Third request must wait until the first request (t=0) leaves the 60s window.
    fc.now = 15.0
    limiter.acquire()
    assert fc.sleeps == [pytest.approx(45.0)]
    assert fc.now == pytest.approx(60.0)


def test_tpm_reserves_reconciles_and_releases_unused_tokens() -> None:
    fc = _FakeClock()
    limiter = RateLimiter(rpm=10, tpm=1000, window_s=60.0, clock=fc.clock, sleep=fc.sleep)

    r1 = limiter.acquire(estimated_input_tokens=400, max_output_tokens=400)
    assert limiter.active_tokens == 800

    # Actual usage was only 300 tokens -> frees 500 tokens so next 600-token call fits immediately.
    limiter.reconcile(r1, actual_tokens=300)
    assert limiter.active_tokens == 300

    r2 = limiter.acquire(estimated_input_tokens=300, max_output_tokens=300)
    assert fc.sleeps == []
    assert limiter.active_tokens == 900

    # Reconciling with None keeps the conservative hold.
    limiter.reconcile(r2, actual_tokens=None)
    assert limiter.active_tokens == 900

    # Next 500-token call must wait for r1 to age out (60s).
    limiter.acquire(estimated_input_tokens=300, max_output_tokens=200)
    assert fc.sleeps == [pytest.approx(60.0)]


def test_tpm_rejects_request_larger_than_full_allowance_without_waiting() -> None:
    fc = _FakeClock()
    limiter = RateLimiter(rpm=10, tpm=500, window_s=60.0, clock=fc.clock, sleep=fc.sleep)

    with pytest.raises(RequestTooLargeError, match="exceeding full TPM allowance"):
        limiter.acquire(estimated_input_tokens=400, max_output_tokens=200)
    assert fc.sleeps == []
    assert limiter.active_requests == 0
    assert limiter.active_tokens == 0


@pytest.mark.parametrize(("rpm", "tpm"), [(2, None), (20, 100), (2, 100)])
def test_two_workers_compete_for_one_remaining_slot(rpm: int, tpm: int | None) -> None:
    fc = _FakeClock()
    owner = RateLimiter(rpm=rpm, tpm=tpm, clock=fc.clock, sleep=fc.sleep)
    owner.acquire(estimated_input_tokens=40)
    _race_for_last_slot(owner)
    assert (owner.active_requests, owner.active_tokens) == (2, 100)
    assert fc.sleeps == []


def test_nvidia_workers_share_40_rpm(tmp_path: Path) -> None:
    cfg = load_provider_config(
        Path("config/providers.yaml"), "nvidia", env={"NVIDIA_BASE_URL": "fake"}
    )
    fc = _FakeClock()
    with live_account(
        cfg.name, rpm=cfg.rpm, cache_dir=tmp_path, clock=fc.clock, sleep=fc.sleep
    ) as owner:
        for _ in range(39):
            owner.acquire(blocking=False)
        _race_for_last_slot(owner)
        assert owner.active_requests == 40
        assert fc.sleeps == []
        assert owner.acquire().timestamp == 60
        assert fc.sleeps == [60]


def _race_for_last_slot(owner: RateLimiter) -> None:
    gate = Barrier(2, timeout=5)

    def compete(worker: str) -> bool:
        gate.wait()
        try:
            owner.acquire(
                estimated_input_tokens=20,
                max_output_tokens=40,
                reservation_id=worker,
                blocking=False,
            )
        except QuotaError as exc:
            assert "unavailable" in str(exc)
            return False
        return True

    with ThreadPoolExecutor(max_workers=2) as pool:
        assert sorted(pool.map(compete, ["first", "second"])) == [False, True]


def test_waiter_rechecks_after_reconciliation_outside_lock() -> None:
    fc = _FakeClock()
    waiting, wake = Event(), Event()

    def sleep(seconds: float) -> None:
        assert seconds == 60
        waiting.set()
        assert wake.wait(5)

    owner = RateLimiter(rpm=2, tpm=100, clock=fc.clock, sleep=sleep)
    first = owner.acquire(max_output_tokens=100)
    with ThreadPoolExecutor(max_workers=1) as pool:
        second = pool.submit(owner.acquire, max_output_tokens=70)
        assert waiting.wait(5)
        owner.reconcile(first, actual_tokens=30)
        wake.set()
        assert second.result(timeout=5).timestamp == 0
    assert owner.active_tokens == 100
    owner.reconcile(first, actual_tokens=30)
    with pytest.raises(QuotaError, match="Conflicting"):
        owner.reconcile(first, actual_tokens=0)
    assert owner.active_tokens == 100


def test_live_account_is_exclusive_across_processes(tmp_path: Path) -> None:
    with live_account("main", rpm=1, cache_dir=tmp_path):
        with live_account("other", rpm=1, cache_dir=tmp_path):
            with pytest.raises(AccountBusyError):
                with live_account("main", rpm=1, cache_dir=tmp_path):
                    pytest.fail("duplicate owner")
        script = """
import sys
from pathlib import Path
from harness.ratelimit import AccountBusyError, live_account

try:
    with live_account("main", rpm=1, cache_dir=Path(sys.argv[1])):
        sys.exit("overlapping run admitted")
except AccountBusyError:
    pass
"""
        subprocess.run([sys.executable, "-c", script, str(tmp_path)], check=True, timeout=10)
    assert {p.suffix for p in tmp_path.iterdir()} == {".lock"}


def test_live_account_releases_after_failure_without_resetting_rpm(tmp_path: Path) -> None:
    fc = _FakeClock()
    with pytest.raises(RuntimeError, match="simulated"):
        with live_account("main", rpm=1, cache_dir=tmp_path, clock=fc.clock, sleep=fc.sleep) as old:
            old.acquire()
            raise RuntimeError("simulated run failure")
    fc.now = 15
    with live_account("main", rpm=1, cache_dir=tmp_path, clock=fc.clock, sleep=fc.sleep) as new:
        assert fc.sleeps == [45.0]
        assert new.acquire().timestamp == 60
        with pytest.raises(QuotaError, match="ownership"):
            old.acquire()


def test_expired_wait_consumes_no_additional_quota() -> None:
    fc = _FakeClock()
    owner = RateLimiter(rpm=1, clock=fc.clock, sleep=fc.sleep)
    owner.acquire(max_output_tokens=20)
    with pytest.raises(QuotaError, match="deadline"):
        owner.acquire(max_output_tokens=20, deadline_monotonic=30)
    assert (owner.active_requests, owner.active_tokens) == (1, 20)
    assert fc.sleeps == []


def test_interrupted_owner_leaves_full_minute_cooldown(tmp_path: Path) -> None:
    script = """
import os
import sys
from pathlib import Path
from harness.ratelimit import live_account

with live_account("main", rpm=1, cache_dir=Path(sys.argv[1])) as owner:
    owner.acquire()
    os._exit(0)
"""
    subprocess.run([sys.executable, "-c", script, str(tmp_path)], check=True, timeout=10)
    fc = _FakeClock()
    with live_account("main", rpm=1, cache_dir=tmp_path, clock=fc.clock, sleep=fc.sleep) as new:
        assert fc.sleeps == [60.0]
        assert new.acquire().timestamp == 60
