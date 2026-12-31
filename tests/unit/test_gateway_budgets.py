"""Race and failure checks on the gateway's actual account admission path."""

import json
import threading
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from harness.budgets import (
    AdmissionJournal,
    AttemptLimitExceeded,
    RecoveryError,
    RunCeilingExceeded,
)
from harness.llm import ProviderConfig, TransientLLMError
from harness.proxy.accounting import gateway_account
from harness.types import Limits, RunPolicy

POLICY = RunPolicy("practice", 2, 1, 10, 5000, 2)
LIMITS = Limits(1, 100, 60, 90, 10)
OK = {
    "choices": [{"message": {"content": "ok"}}],
    "usage": {"prompt_tokens": 5, "completion_tokens": 7},
}


def account(path, transport, policy=POLICY):
    return gateway_account(
        path,
        policy,
        ProviderConfig("fake", "https://example.invalid", "KEY", 40),
        account_alias="test",
        model="fixture",
        max_output_tokens=300,
        cache_dir=path,
        transport=transport,
    )


def chat(owner, key="a", call="first"):
    return owner.client({}, attempt_key=key).chat(
        [], [], SimpleNamespace(call_id=call, request_seq=1)
    )


@pytest.mark.parametrize("cap", ["max_model_calls", "max_upstream_requests", "max_total_tokens"])
def test_last_slot_race(tmp_path, cap):
    policy = (
        POLICY
        if cap == "max_model_calls"
        else replace(POLICY, **{cap: 1 if cap == "max_upstream_requests" else 100})
    )
    start = threading.Barrier(2)
    transport = Mock(return_value=OK)
    with account(tmp_path, transport, policy) as owner:
        for key in ("a", "b"):
            owner.journal.register(key, LIMITS)

        def worker(key):
            start.wait(2)
            try:
                chat(owner, "a" if cap == "max_model_calls" else key, key)
                return "ok"
            except (AttemptLimitExceeded, RunCeilingExceeded) as exc:
                return str(exc)

        with ThreadPoolExecutor(2) as pool:
            assert set(pool.map(worker, ["a", "b"])) == {"ok", cap}
        assert transport.call_count == owner.limiter.active_requests == 1
        assert len(owner.journal.logical_calls) == 1


def test_ack_failure_blocks_dispatch_and_future_requests(tmp_path):
    transport = Mock()
    with account(tmp_path, transport) as owner:

        def fail(entry):
            if entry["action"] == "reserve":
                raise OSError("disk full")

        owner.journal.persist = fail
        with pytest.raises(OSError, match="disk full"):
            chat(owner)
        with pytest.raises(RecoveryError):
            chat(owner, "b")
        assert owner.limiter.active_requests == 0
        transport.assert_not_called()


def test_clamp_usage_and_overrun(tmp_path):
    response = {**OK, "usage": {"prompt_tokens": 90, "completion_tokens": 20}}
    transport = Mock(side_effect=[OK, response])
    with account(tmp_path, transport) as owner:
        owner.journal.register("a", replace(LIMITS, max_model_calls=3))
        chat(owner)
        with pytest.raises(AttemptLimitExceeded, match="max_tokens"):
            chat(owner, call="second")
        with pytest.raises(AttemptLimitExceeded):
            chat(owner, call="third")
        first, second = [c.args[0]["max_tokens"] for c in transport.call_args_list]
        assert 0 < second == first - 12 < 100
        assert owner.limiter.active_tokens == 122
        entries = [json.loads(row) for row in owner.journal.path.read_text().splitlines()]
        assert entries[2]["enforcement"] == "estimated" and entries[-1]["overrun"]
        assert entries[-1]["usage_source"] == "provider"
        assert AdmissionJournal(tmp_path, POLICY, resume=True).overruns == {"a"}


def test_lost_response_keeps_hold_and_exhausts_tokens(tmp_path):
    transport = Mock(side_effect=TransientLLMError("response lost"))
    with account(tmp_path, transport) as owner:
        owner.journal.register("a", replace(LIMITS, max_model_calls=2))
        with pytest.raises(TransientLLMError):
            chat(owner)
        assert owner.limiter.active_tokens == 100
    restored = AdmissionJournal(tmp_path, POLICY, resume=True)
    restored.register("a", replace(LIMITS, max_model_calls=2))
    with pytest.raises(AttemptLimitExceeded, match="max_tokens"):
        restored.output_cap("a", "another", 1, 10)
    assert list(restored.holds.values()) == [100]
    transport.assert_called_once()


@pytest.mark.parametrize("after_send", [False, True])
def test_scoped_cancellation_preserves_only_transmitted_holds(tmp_path, after_send):
    from harness.proxy.identity import AttemptCredentials, CredentialError
    from harness.runner import AttemptIdentity

    identity = AttemptIdentity("run", "react", "practice/task", 0, 1)
    credentials = AttemptCredentials()
    token = credentials.issue(identity)
    ctx = credentials.authorize("Bearer " + token, "127.0.0.1")

    def lost(payload, timeout):
        credentials.revoke(identity)
        raise TransientLLMError("lost after dispatch")

    transport = Mock(side_effect=lost)
    with account(tmp_path, transport) as owner:
        owner.journal.register(identity.attempt_key, LIMITS)
        original = owner.journal.reserve

        def reserve(*args, **kwargs):
            original(*args, **kwargs)
            credentials.revoke(identity)

        if not after_send:
            owner.journal.reserve = reserve
        with pytest.raises(TransientLLMError if after_send else CredentialError):
            owner.client({}).chat([], [], ctx)
        assert transport.call_count == owner.limiter.active_requests == int(after_send)
    restored = AdmissionJournal(tmp_path, POLICY, resume=True)
    assert len(restored.holds) == len(restored.logical_calls) == int(after_send)
    assert len(restored.cancelled) == int(not after_send)


def test_model_drift_blocks_new_requests_after_restart(tmp_path):
    from harness.llm import ModelDriftError

    transport = Mock(return_value={**OK, "model": "wrong"})
    with account(tmp_path, transport) as owner:
        with pytest.raises(ModelDriftError):
            chat(owner)
        with pytest.raises(ModelDriftError):
            chat(owner, "other")
    transport.assert_called_once()
    recovered = AdmissionJournal(tmp_path, POLICY, resume=True)
    assert recovered.ceiling() == "ModelDriftError" and recovered.identity_mismatch == "a"


def test_identity_pause_survives_simultaneous_token_overrun(tmp_path):
    transport = Mock(
        return_value={
            **OK,
            "model": "wrong",
            "usage": {"prompt_tokens": 12, "completion_tokens": 99},
        }
    )
    with account(tmp_path, transport) as owner:
        owner.journal.register("a", LIMITS)
        with pytest.raises(AttemptLimitExceeded, match="max_tokens"):
            chat(owner)
    recovered = AdmissionJournal(tmp_path, POLICY, resume=True)
    assert recovered.ceiling() == "ModelDriftError"
    assert sum(recovered.settled.values()) == 111
