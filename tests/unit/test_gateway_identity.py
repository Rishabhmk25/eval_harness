"""Exercise the agent-facing listener with two attempts and fake inference."""

import json
import threading
from contextlib import contextmanager
from dataclasses import asdict, replace
from http.client import HTTPConnection
from unittest.mock import Mock

import pytest

from harness.budgets import AdmissionJournal
from harness.llm import FakeLLM, OpenAICompatibleLLM, ProviderConfig, TransientLLMError
from harness.proxy.identity import AttemptCredentials, CredentialError
from harness.proxy.server import CHAT_COMPLETIONS_PATH, RequestPolicy, create_gateway_server
from harness.ratelimit import RateLimiter
from harness.runner import AttemptIdentity
from harness.types import Reply, RunPolicy, Usage

FIRST = AttemptIdentity("run", "react", "practice/task", 0, 1)
SECOND = replace(FIRST, attempt_number=2)
BODY = {"model": "scripted-v1", "messages": [{"role": "user", "content": "hello"}]}
CONFIG = ProviderConfig("fake", "https://fixture.invalid/v1", "FAKE_KEY", 40)
POLICY = RequestPolicy(BODY["model"], upstream=CONFIG.base_url)


@contextmanager
def serving(llm, *, policy=None, clock=lambda: 0):
    with create_gateway_server(llm, policy=policy, clock=clock) as server:
        thread = threading.Thread(target=server.serve_forever, args=(0.01,), daemon=True)
        thread.start()
        try:
            yield server
        finally:
            server.shutdown()
            thread.join()


def post(server, token=None, *, extra=(), body=BODY):
    data = json.dumps(body).encode()
    conn = HTTPConnection(*server.server_address[:2], timeout=3)
    try:
        conn.putrequest("POST", CHAT_COMPLETIONS_PATH)
        conn.putheader("Content-Length", str(len(data)))
        if token:
            conn.putheader("Authorization", f"Bearer {token}")
        for name, value in extra:
            conn.putheader(name, value)
        conn.endheaders(data)
        response = conn.getresponse()
        result = response.read().decode()
        if token:
            assert token not in result
        return response.status
    finally:
        conn.close()


def test_invalid_expired_revoked_and_mismatched_credentials_never_call_inference():
    now = 5.0
    llm = FakeLLM([])
    with serving(llm, clock=lambda: now) as server:
        credentials = server.credentials
        token = credentials.issue(FIRST, ttl_s=2)
        other = credentials.issue(SECOND)
        assert post(server) == 401
        assert post(server, "x" * 43) == 401
        assert post(server, extra=[("Authorization", f"Basic {token}")]) == 401
        assert post(server, token, extra=[("Authorization", f"Bearer {other}")]) == 401
        assert post(server, token, extra=[("X-Attempt-Key", SECOND.attempt_key)]) == 401
        assert post(server, token, body={**BODY, "attempt_key": SECOND.attempt_key}) == 400
        credentials.revoke(SECOND)
        credentials.revoke(SECOND)
        assert post(server, other) == 401
        now = 7.0
        assert post(server, token) == 401
        peer_token = credentials.issue(SECOND, peer_ip="192.0.2.25")
        assert post(server, peer_token, extra=[("X-Forwarded-For", "192.0.2.25")]) == 401
        assert llm.calls == []


def test_attempts_keep_independent_identity_sequence_and_rotation():
    reply = Reply({"role": "assistant", "content": "done"}, Usage(1, 2))
    llm = FakeLLM([reply] * 4)
    with serving(llm) as server:
        first = server.credentials.issue(FIRST)
        second = server.credentials.issue(SECOND)
        assert post(server, first, extra=[("X-Attempt-Key", FIRST.attempt_key)]) == 200
        assert post(server, second) == 200
        fresh = server.credentials.issue(FIRST)
        assert post(server, first) == 401
        assert post(server, fresh) == 200
        server.credentials.revoke(FIRST)
        assert post(server, second) == 200
        assert [(c["attempt_key"], c["request_seq"]) for c in llm.calls] == [
            (FIRST.attempt_key, 1),
            (SECOND.attempt_key, 1),
            (FIRST.attempt_key, 2),
            (SECOND.attempt_key, 2),
        ]
        assert all(t not in repr(llm.calls) for t in (first, second, fresh))


def test_shared_client_records_resolved_attempt_without_forwarding_credentials(tmp_path):
    transport = Mock(
        return_value={"model": BODY["model"], "choices": [{"message": {"content": "ok"}}]}
    )
    journal = AdmissionJournal(tmp_path, RunPolicy("practice", 2, 1, 2, 2000, 1), resume=False)
    llm = OpenAICompatibleLLM(
        model=BODY["model"],
        config=CONFIG,
        transport=transport,
        journal=journal,
        account_limiter=RateLimiter(rpm=40),
        max_output_tokens=32,
    )
    with serving(llm, policy=POLICY) as server:
        for identity in (FIRST, SECOND):
            token = server.credentials.issue(identity)
            assert post(server, token) == 200
            assert transport.call_args.args[0] == {**BODY, "max_tokens": 32}
            assert token not in repr(llm.call_evidence)
            assert token not in journal.path.read_text()
        entries = [json.loads(line) for line in journal.path.read_text().splitlines()]
        assert [e["attempt_key"] for e in entries if e["action"] == "reserve"] == [
            FIRST.attempt_key,
            SECOND.attempt_key,
        ]
        assert [e.attempt_key for e in llm.call_evidence] == [FIRST.attempt_key, SECOND.attempt_key]


def test_expiry_during_quota_wait_releases_unsent_reservation():
    now = 0.0

    def advance(seconds):
        nonlocal now
        now += seconds

    limiter = RateLimiter(rpm=1, clock=lambda: now, sleep=advance)
    limiter.acquire()
    transport = Mock()
    llm = OpenAICompatibleLLM(
        model=BODY["model"],
        config=CONFIG,
        transport=transport,
        account_limiter=limiter,
        max_output_tokens=32,
    )
    with serving(llm, policy=POLICY, clock=lambda: now) as server:
        token = server.credentials.issue(FIRST, ttl_s=10)
        assert post(server, token) == 401
        assert limiter.active_requests == 0
        transport.assert_not_called()


def test_revocation_during_backoff_stops_retry():
    transport = Mock(side_effect=TransientLLMError("retry"))
    llm = OpenAICompatibleLLM(
        model=BODY["model"],
        config=CONFIG,
        transport=transport,
        sleep=lambda _: server.credentials.revoke(FIRST),
    )
    with serving(llm, policy=POLICY) as server:
        token = server.credentials.issue(FIRST)
        assert post(server, token) == 401
        transport.assert_called_once()
        assert llm.call_evidence[0].attempt_key == FIRST.attempt_key


def test_credentials_are_run_local_and_short_lived():
    credentials = AttemptCredentials()
    token = credentials.issue(FIRST)
    with pytest.raises(CredentialError):
        AttemptCredentials().authorize(f"Bearer {token}", "127.0.0.1")
    with pytest.raises(ValueError, match="another run"):
        credentials.issue(replace(FIRST, run_id="other"))
    for ttl in (0, -1, True, float("nan"), float("inf"), 901):
        with pytest.raises(ValueError, match="lifetime"):
            credentials.issue(FIRST, ttl_s=ttl)


def test_gateway_retry_journals_one_call_and_two_distinct_transmissions(tmp_path):
    from harness.analysis.report import _ledger
    from harness.proxy.accounting import gateway_account
    from harness.ratelimit import AccountBusyError, live_account

    policy = RunPolicy("practice", 2, 2, 2, 2000, 1)
    sends = []

    def transport(payload, timeout):
        # The durable reservation must already exist on entry to the transport.
        snapshot = AdmissionJournal(tmp_path, policy, resume=True)
        assert len(snapshot.logical_calls) == 1
        assert len(snapshot.holds) == len(sends) + 1
        sends.append(payload)
        if len(sends) == 1:
            raise TransientLLMError("response lost")
        return {
            "model": BODY["model"],
            "choices": [{"message": {"content": "ok"}}],
            "usage": {"prompt_tokens": 7, "completion_tokens": 3},
        }

    with (
        gateway_account(
            tmp_path,
            policy,
            CONFIG,
            account_alias="fixture",
            model=BODY["model"],
            max_output_tokens=32,
            cache_dir=tmp_path,
            transport=transport,
            sleep=lambda _: None,
        ) as owner,
        serving(owner, policy=POLICY) as server,
    ):
        with pytest.raises(AccountBusyError), live_account("fixture", rpm=40, cache_dir=tmp_path):
            pytest.fail("second account owner")
        token = server.credentials.issue(FIRST)
        assert post(server, token) == 200
        assert owner.limiter.active_requests == 2
        evidence = server.llm.call_evidence
        assert [e.transmission_index for e in evidence] == [1, 2]
        assert evidence[0].call_id == evidence[1].call_id
        assert owner.journal.logical_calls == {(FIRST.attempt_key, evidence[0].call_id): 2}
        entries = [json.loads(line) for line in owner.journal.path.read_text().splitlines()]
        assert [entry["action"] for entry in entries] == [
            "open",
            "logical_call",
            "reserve",
            "reserve",
            "settle",
        ]
        first, second = entries[2:4]
        assert first["call_id"] == second["call_id"] == evidence[0].call_id
        a, b = first["transmission_id"], second["transmission_id"]
        assert a != b
        assert owner.journal.holds == {a: first["tokens"]}
        assert owner.limiter.active_tokens == first["tokens"] + 10
        assert owner.journal.settled == {b: 10}
        owner.journal.settle(b, 10)
        assert owner.journal.seq == len(entries)
        assert post(server, server.credentials.issue(SECOND)) == 429
        assert len(sends) == owner.limiter.active_requests == 2

    restored = AdmissionJournal(tmp_path, policy, resume=True)
    assert restored.logical_calls == owner.journal.logical_calls
    assert restored.holds == {a: first["tokens"]}
    assert restored.settled == {b: 10}
    ledger = _ledger(tmp_path, {"mode": "live", "policy": asdict(policy)})
    assert ledger["unresolved_holds"] == 1
    assert ledger["held_tokens"] == first["tokens"]
    assert ledger["settled_tokens"] == 10


def test_provider_gateway_requires_account_owner():
    llm = OpenAICompatibleLLM(model=BODY["model"], config=CONFIG)
    with pytest.raises(ValueError, match="gateway account"):
        create_gateway_server(llm, policy=POLICY)
