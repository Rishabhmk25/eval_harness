import json
import os
import subprocess
from dataclasses import replace
from pathlib import Path
from unittest.mock import Mock

import pytest

from harness import artifacts
from harness.budgets import AdmissionJournal, RecoveryError, RunCeilingExceeded
from harness.experiment import run_plan
from harness.llm import ProviderConfig
from harness.planner import plan_experiment
from harness.ratelimit import AccountBusyError, live_account
from harness.recovery import History, own_run, read_histories, run_lock
from harness.runner import AttemptExecution, AttemptIdentity, HostCapacity
from harness.sandbox import DockerTimeoutError
from harness.types import Attempt

CAPACITY = HostCapacity(8192, 4, 8192)


@pytest.fixture
def plan():
    return plan_experiment(Path("experiments/smoke.yaml"), concurrency_override=1)


def finish(job, outcome="passed", reason="done"):
    identity = job.writer.identity
    record = Attempt(
        identity.to_dict(), config_hash=job.config_hash, outcome=outcome, reason_code=reason
    )
    job.writer.finish(record, None)
    return AttemptExecution(identity, None, None, None, record=record)


def test_failed_commit_consumes_start_and_blocks_scheduling(plan, tmp_path, monkeypatch):
    args = dict(runs_dir=tmp_path, host_capacity=CAPACITY, execute=finish)
    directory = tmp_path / "run"
    with monkeypatch.context() as m:
        m.setattr(artifacts, "_publish", Mock(side_effect=OSError("disk full")))
        with pytest.raises(OSError, match="disk full"):
            run_plan(plan, "run", **args)
    assert not list(directory.rglob("record.json"))
    assert len(list(directory.rglob("attempt-1"))) == 1
    result = run_plan(plan, "run", resume=True, **args)
    assert [a.identity.attempt_number for a in result.completed] == [2, 1, 1, 1]
    assert not run_plan(plan, "run", resume=True, **args).completed
    with run_lock(directory, resume=True), pytest.raises(RecoveryError, match="active"):
        run_plan(plan, "run", resume=True, **args)
    with pytest.raises(RecoveryError, match="Changed configuration"):
        run_plan(replace(plan, schedule_seed=99), "run", resume=True, **args)


def test_retry_cap_and_unknown_termination(plan, tmp_path):
    def execute(job):
        if job.trial == plan.trials[0]:
            return finish(job, None, "unknown_termination")
        return finish(job, "infra_error")

    args = dict(runs_dir=tmp_path, host_capacity=CAPACITY, execute=execute)
    result = run_plan(plan, "run", **args)
    assert len(result.completed) == 7
    assert not run_plan(plan, "run", resume=True, **args).completed
    directory = tmp_path / "run"
    histories = read_histories(directory, json.loads((directory / "manifest.json").read_text()))
    assert [len(h.attempts) for h in histories] == [1, 2, 2, 2]


def test_restored_live_holds_and_locks(plan, tmp_path):
    plan = replace(
        plan,
        mode="live",
        policy=replace(plan.policy, max_upstream_requests=2, max_total_tokens=100),
    )
    account = ProviderConfig("fake", "https://invalid.example", "FAKE_KEY", 40)

    def reserve(job):
        with pytest.raises(AccountBusyError), live_account("test", rpm=40, cache_dir=tmp_path):
            pytest.fail("overlapping live owner")
        job.journal.reserve("tx1", 50, job.writer.identity.attempt_key)
        job.journal.settle("tx1", 20)
        job.journal.reserve("tx2", 80, job.writer.identity.attempt_key)
        raise RunCeilingExceeded("stop")

    args = dict(
        runs_dir=tmp_path,
        cache_dir=tmp_path,
        provider=account,
        account_alias="test",
        host_capacity=CAPACITY,
    )
    result = run_plan(plan, "run", execute=reserve, **args)
    assert result.stop_reason and not result.completed
    directory = tmp_path / "run"
    journal = AdmissionJournal(directory, plan.policy, resume=True)
    assert journal.holds == {"tx2": 80} and journal.settled == {"tx1": 20}
    with pytest.raises(RunCeilingExceeded):
        journal.reserve("tx3", 1, "other")
    resumed = run_plan(plan, "run", resume=True, execute=finish, **args)
    assert len(resumed.pending) == 4 and not resumed.completed
    assert not list(directory.rglob("record.json"))
    path = directory / "admission.jsonl"
    text = path.read_text()
    path.write_text(text.replace('"tokens": 80', '"tokens": null'))
    with pytest.raises(RecoveryError, match="Unbounded"):
        run_plan(plan, "run", resume=True, execute=finish, **args)
    path.write_text(text[:-3])
    with pytest.raises(RecoveryError, match="Truncated"):
        run_plan(plan, "run", resume=True, execute=finish, **args)
    path.write_text("".join(text.splitlines(keepends=True)[:-1]))
    with pytest.raises(RecoveryError, match="Damaged"):
        run_plan(plan, "run", resume=True, execute=finish, **args)
    path.unlink()
    with pytest.raises(RecoveryError, match="Missing"):
        run_plan(plan, "run", resume=True, execute=finish, **args)


def test_scoped_recovery_twice_and_unresponsive_daemon(tmp_path):
    directory = tmp_path / "run"
    identity = AttemptIdentity("run", "react", "practice/task", 0, 1)
    histories = [History("react", "practice/task", "digest", 0, (None,))]
    labels = identity.to_labels()
    resources = {
        "a" * 64: labels.to_dict(),
        "b" * 64: replace(labels, role="grader").to_dict(),
        "c" * 64: replace(labels, project="foreign").to_dict(),
        "d" * 64: replace(labels, run_id="active").to_dict(),
        "e" * 64: replace(labels, attempt_number=None).to_dict(),
    }

    def command(args, *, timeout_s):
        assert timeout_s == 30
        if args[0] == "ps":
            assert "label=io.eval-harness.run_id=run" in args
            output = "\n".join(resources)
        elif args[0] == "inspect":
            if hung:
                raise DockerTimeoutError("hung", timeout_s=30)
            output = json.dumps(resources[args[-1]])
        else:
            assert args[:2] == ["rm", "-f"]
            del resources[args[-1]]
            output = ""
        return subprocess.CompletedProcess(args, 0, stdout=output.encode())

    client = Mock()
    client.run.side_effect = command
    with run_lock(directory, resume=False):
        marker = directory / "owner.json"
        boot = Path("/proc/sys/kernel/random/boot_id").read_text().strip()
        marker.write_text(json.dumps({"boot": boot, "pid": os.getpid()}))
        with (
            pytest.raises(RecoveryError, match="still active"),
            own_run(directory, histories, client),
        ):
            pytest.fail()
        client.run.assert_not_called()
        stale = json.dumps({"boot": "previous-boot", "pid": 100})
        marker.write_text(stale)
        hung = True
        with (
            pytest.raises(RecoveryError, match="unverified"),
            own_run(directory, histories, client),
        ):
            pytest.fail()
        assert marker.exists() and len(resources) == 5
        assert "a" * 64 in (directory / "recovery.jsonl").read_text()
        hung = False
        for _ in range(2):
            marker.write_text(stale)
            with own_run(directory, histories, client):
                assert set(resources) == {"c" * 64, "d" * 64, "e" * 64}


def test_provider_retry_journal_is_durable_before_send(plan, tmp_path):
    from types import SimpleNamespace

    from harness.llm import OpenAICompatibleLLM, TransientLLMError
    from harness.ratelimit import RateLimiter

    policy = replace(plan.policy, max_upstream_requests=2, max_total_tokens=2000)
    journal = AdmissionJournal(tmp_path, policy, resume=False)
    sent = []

    def transport(payload, timeout):
        restored = AdmissionJournal(tmp_path, policy, resume=True)
        assert len(restored.holds) == len(sent) + 1
        sent.append(payload)
        if len(sent) == 1:
            raise TransientLLMError("connection reset after send")
        return {
            "model": "scripted",
            "choices": [{"message": {"content": "done"}}],
            "usage": {"prompt_tokens": 10, "completion_tokens": 2},
        }

    limiter = RateLimiter(rpm=40)
    client = OpenAICompatibleLLM(
        model="scripted",
        transport=transport,
        account_limiter=limiter,
        journal=journal,
        max_output_tokens=100,
        sleep=lambda _: None,
    )
    client.chat([], [], SimpleNamespace(call_id="one", request_seq=1))
    restored = AdmissionJournal(tmp_path, policy, resume=True)
    assert len(restored.holds) == 1 and list(restored.settled.values()) == [12]
    with pytest.raises(RunCeilingExceeded):
        client.chat([], [], SimpleNamespace(call_id="two", request_seq=2))
    assert len(sent) == limiter.active_requests == 2


def test_concurrent_admission_for_last_tokens(plan, tmp_path):
    from concurrent.futures import ThreadPoolExecutor

    policy = replace(plan.policy, max_upstream_requests=5, max_total_tokens=100)
    journal = AdmissionJournal(tmp_path, policy, resume=False)

    def reserve(i):
        try:
            journal.reserve(str(i), 70, "key")
        except RunCeilingExceeded:
            return False
        return True

    with ThreadPoolExecutor(max_workers=2) as pool:
        assert sum(pool.map(reserve, [1, 2])) == 1
    restored = AdmissionJournal(tmp_path, policy, resume=True)
    assert list(restored.holds.values()) == [70]
    with pytest.raises(RunCeilingExceeded, match="max_total_tokens"):
        restored.reserve("cannot-fit", 31, "key")
    restored.reserve("last", 30, "key")
    assert restored.ceiling() == "max_total_tokens"
