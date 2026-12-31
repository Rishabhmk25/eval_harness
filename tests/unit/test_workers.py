"""Unit tests for T2.3.1 worker pool/capacity checks and T2.3.2 quota stops."""

from __future__ import annotations

from pathlib import Path

import pytest

from harness.planner import PlannedTrial, plan_experiment
from harness.ratelimit import DailyQuotaExceeded
from harness.runner import (
    AttemptExecution,
    AttemptIdentity,
    CapacityError,
    HostCapacity,
    RunCeilingExceeded,
    check_host_capacity,
    run_experiment,
)
from harness.types import Attempt, Grade


def _make_execution(trial: PlannedTrial, *, outcome: str = "passed") -> AttemptExecution:
    identity = AttemptIdentity(
        run_id="r-test",
        arm_id=trial.arm_id,
        task_key=trial.task_key,
        repeat=trial.repeat,
        attempt_number=1,
    )
    record = Attempt(
        identity=identity.to_dict(),
        outcome=outcome,  # type: ignore[arg-type]
        reason_code=outcome,
        correctness=(outcome == "passed"),
        within_budget=True,
    )
    return AttemptExecution(
        identity=identity,
        agent_result=None,
        submission=None,
        grade=Grade(correctness=(outcome == "passed"), reason=outcome),
        record=record,
    )


def test_capacity_check_refuses_insufficient_ram_cpu_and_disk() -> None:
    # RAM exceeded: 2 * 2048 + 2048 = 6144 MiB required.
    with pytest.raises(CapacityError, match="RAM"):
        check_host_capacity(
            concurrency=2,
            remaining_attempts=4,
            has_gateway=False,
            capacity=HostCapacity(available_ram_mib=4096, logical_cpus=8, free_disk_mib=10_000),
        )

    # CPU exceeded with live gateway: 4 CPUs - 2 reserved = 2 max workers.
    with pytest.raises(CapacityError, match="CPU"):
        check_host_capacity(
            concurrency=3,
            remaining_attempts=4,
            has_gateway=True,
            capacity=HostCapacity(available_ram_mib=16_384, logical_cpus=4, free_disk_mib=10_000),
        )

    # Disk exceeded: 2048 + 8 * 16 = 2176 MiB required.
    with pytest.raises(CapacityError, match="disk"):
        check_host_capacity(
            concurrency=1,
            remaining_attempts=8,
            has_gateway=False,
            capacity=HostCapacity(available_ram_mib=16_384, logical_cpus=8, free_disk_mib=1000),
        )


def test_worker_crash_does_not_cancel_other_trials() -> None:
    manifest = plan_experiment(Path("experiments/smoke.yaml"), concurrency_override=2)
    cap = HostCapacity(available_ram_mib=16_384, logical_cpus=8, free_disk_mib=20_000)

    def execute(trial: PlannedTrial) -> AttemptExecution:
        if trial.order_index == 0:
            raise RuntimeError("boom in trial 0")
        return _make_execution(trial)

    res = run_experiment(manifest, execute, host_capacity=cap)
    assert len(res.completed) == 3
    assert len(res.worker_errors) == 1
    assert res.worker_errors[0][0].order_index == 0
    assert res.pending == ()
    assert res.stop_reason is None


@pytest.mark.parametrize("exc_cls", [DailyQuotaExceeded, RunCeilingExceeded])
def test_quota_stop_drains_active_and_leaves_pending_without_fabricated_outcome(
    exc_cls: type[Exception],
) -> None:
    manifest = plan_experiment(Path("experiments/smoke.yaml"), concurrency_override=1)
    cap = HostCapacity(available_ram_mib=16_384, logical_cpus=8, free_disk_mib=20_000)
    calls = 0

    def execute(trial: PlannedTrial) -> AttemptExecution:
        nonlocal calls
        calls += 1
        if calls == 2:
            raise exc_cls("ceiling hit")
        return _make_execution(trial)

    res = run_experiment(manifest, execute, host_capacity=cap)
    assert res.stop_reason == exc_cls.__name__
    assert len(res.completed) == 1
    assert res.completed[0].record is not None
    assert res.completed[0].record.outcome == "passed"
    assert res.worker_errors == ()
    # Remaining 2 trials stay pending with no fabricated outcome.
    assert len(res.pending) == 2


@pytest.mark.parametrize("reason", ["ModelDriftError", "PermanentLLMError"])
def test_nonretryable_provider_error_stops_scheduling(reason):
    from dataclasses import replace

    plan = plan_experiment(Path("experiments/smoke.yaml"), concurrency_override=1)
    result = run_experiment(
        plan,
        lambda t: replace(_make_execution(t, outcome="infra_error"), infra_reason=reason),
        host_capacity=HostCapacity(8192, 4, 8192),
    )
    assert result.stop_reason == reason and len(result.pending) == 3
