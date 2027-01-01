"""Persistent per-model limits for a single live account. All clocks are simulated."""

import json
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime
from pathlib import Path
from threading import Barrier

import pytest

from harness.llm import ConfigError, load_provider_config
from harness.ratelimit import DailyQuotaExceeded, QuotaError, live_account

CONFIG = Path("config/providers.yaml")


@pytest.mark.parametrize(
    ("model", "limits"),
    [
        ("llama-3.1-8b-instant", (30, 14400, 6000, 500000)),
        ("llama-3.3-70b-versatile", (30, 1000, 12000, 100000)),
        ("openai/gpt-oss-120b", (30, 1000, 8000, 200000)),
        ("openai/gpt-oss-20b", (30, 1000, 8000, 200000)),
        ("qwen/qwen3-32b", (60, 1000, 6000, 500000)),
        ("qwen/qwen3.8-27b", (30, 1000, 8000, 200000)),
        ("meta-llama/llama-4-scout-17b-16e-instruct", (30, 1000, 30000, 500000)),
        ("moonshotai/kimi-k2-instruct", (60, 1000, 10000, 300000)),
    ],
)
def test_groq_model_limits(model, limits):
    cfg = load_provider_config(CONFIG, "groq", model=model, env={"GROQ_BASE_URL": "fake"})
    assert (cfg.rpm, cfg.rpd, cfg.tpm, cfg.tpd) == limits
    assert cfg.reset_timezone == "UTC"


@pytest.mark.parametrize("model", [None, "unknown", "whisper-large-v3-turbo"])
def test_require_known_groq_chat_model(model):
    with pytest.raises(ConfigError, match="quota profile"):
        load_provider_config(CONFIG, "groq", model=model, env={"GROQ_BASE_URL": "fake"})


@pytest.mark.parametrize("override", [None, "40", "60"])
def test_nvidia_only_uses_rpm(tmp_path, override):
    env = {"NVIDIA_BASE_URL": "fake"}
    if override is not None:
        env["NVIDIA_RPM"] = override
    cfg = load_provider_config(CONFIG, "nvidia", model="example", env=env)
    assert cfg.rpm == 40
    assert cfg.tpm is cfg.rpd is cfg.tpd is cfg.reset_timezone is None
    clock = Clock()
    with live_account(
        "nvidia", rpm=cfg.rpm, cache_dir=tmp_path, clock=lambda: clock.now, sleep=clock.sleep
    ) as owner:
        for _ in range(40):
            assert owner.acquire(max_output_tokens=2000).timestamp == 0
        assert owner.active_requests == 40
        assert owner.acquire().timestamp == 60
    assert not list(tmp_path.glob("*.json"))


class Clock:
    now = 0.0
    midnight = datetime(2026, 1, 2, tzinfo=UTC).timestamp()

    def sleep(self, seconds):
        self.now += seconds

    def account(self, root, model="a", **limits):
        return live_account(
            "groq",
            cache_dir=root,
            rpm=30,
            model=model,
            reset_timezone="UTC",
            clock=lambda: self.now,
            sleep=self.sleep,
            wall_clock=lambda: self.midnight + self.now - 3600,
            **limits,
        )


def test_hold_survives_restart_and_settles_by_id_once(tmp_path):
    clock = Clock()
    with clock.account(tmp_path, tpd=100) as first:
        hold = first.acquire(reservation_id="tx", estimated_input_tokens=20, max_output_tokens=80)
        first.reconcile(hold, actual_tokens=None)
        state = json.loads((tmp_path / "account-groq.daily.json").read_text())
        assert state["reset_timezone"] == "UTC"
        assert state["models"]["a"]["holds"] == {"tx": 100}
    with clock.account(tmp_path, tpd=100) as second:
        with pytest.raises(DailyQuotaExceeded, match="TPD"):
            second.acquire(max_output_tokens=1)
        second.reconcile("tx", actual_tokens=30)
        second.reconcile("tx", actual_tokens=30)
        with pytest.raises(QuotaError, match="Conflicting"):
            second.reconcile("tx", actual_tokens=0)
        second.acquire(max_output_tokens=70)
    with clock.account(tmp_path, tpd=100) as third:
        with pytest.raises(DailyQuotaExceeded):
            third.acquire(max_output_tokens=1)


def test_quota_resets_at_midnight_with_late_settlement(tmp_path):
    clock = Clock()
    clock.now = 3599.5
    with clock.account(tmp_path, rpd=1, tpd=100) as owner:
        yesterday = owner.acquire(max_output_tokens=100)
        with pytest.raises(DailyQuotaExceeded, match="RPD"):
            owner.acquire()
        assert clock.now == 3599.5
        clock.now = 3600
        owner.acquire(max_output_tokens=100)
        owner.reconcile(yesterday, actual_tokens=5)
        assert owner.active_tokens == 105
        with pytest.raises(DailyQuotaExceeded):
            owner.acquire()
    with clock.account(tmp_path, tpd=100) as restarted:
        with pytest.raises(DailyQuotaExceeded, match="TPD"):
            restarted.acquire(max_output_tokens=1)


def test_model_switch_preserves_holds_and_definite_cancellation(tmp_path):
    clock = Clock()
    with clock.account(tmp_path, rpd=1) as owner:
        first = owner.acquire()
        owner.cancel_before_send(first)
        owner.acquire()
    with clock.account(tmp_path, model="b", rpd=1) as other:
        other.acquire()
    with clock.account(tmp_path, rpd=1) as owner:
        with pytest.raises(DailyQuotaExceeded):
            owner.acquire()


def test_one_winner_for_final_daily_hold(tmp_path):
    gate = Barrier(2, timeout=3)
    with Clock().account(tmp_path, tpd=10) as owner:

        def compete(i):
            gate.wait()
            try:
                owner.acquire(reservation_id=str(i), max_output_tokens=10)
            except DailyQuotaExceeded:
                return False
            return True

        with ThreadPoolExecutor(2) as pool:
            assert sorted(pool.map(compete, range(2))) == [False, True]
        assert owner.active_requests == 1


def test_failed_publish_blocks_admission_and_preserves_prior_snapshot(tmp_path, monkeypatch):
    clock = Clock()
    with clock.account(tmp_path, rpd=2) as owner:
        owner.acquire()

        def fail(*args):
            raise OSError("disk full")

        with monkeypatch.context() as patch:
            patch.setattr(Path, "replace", fail)
            with pytest.raises(OSError, match="disk full"):
                owner.acquire()
        assert owner.active_requests == 1
        with pytest.raises(QuotaError, match="persistence"):
            owner.acquire()
    with clock.account(tmp_path, rpd=2) as owner:
        owner.acquire()
        with pytest.raises(DailyQuotaExceeded):
            owner.acquire()


def test_daily_requires_timezone_and_refuses_corrupt_state(tmp_path):
    with pytest.raises(ValueError, match="reset_timezone"):
        with live_account("groq", rpm=10, rpd=5, cache_dir=tmp_path):
            pytest.fail("missing timezone accepted")
    (tmp_path / "account-groq.daily.json").write_text("{")
    with pytest.raises(QuotaError, match="snapshot"):
        with Clock().account(tmp_path, rpd=10):
            pytest.fail("corrupt daily state accepted")
