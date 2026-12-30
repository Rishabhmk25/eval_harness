"""Offline end-to-end replay, including a process death inside a real sandbox."""

import json
import subprocess
import sys
import uuid
from pathlib import Path
from unittest.mock import Mock

import pytest

from harness.analysis.statistics import load_arm, summarize
from harness.artifacts import ReplayError
from harness.experiment import replay_attempt, run_plan
from harness.planner import plan_experiment
from harness.ratelimit import RateLimiter
from harness.recovery import read_histories
from harness.runner import HostCapacity
from harness.sandbox import ContainerConfig, ContainerSandbox, ResourceLabels

pytestmark = pytest.mark.docker


def test_crash_resume_replay(tmp_path, monkeypatch):
    run = "resume-" + uuid.uuid4().hex
    directory = tmp_path / run
    child = """
import os, sys
from pathlib import Path
from harness.experiment import run_plan,ReActAdapter
from harness.planner import plan_experiment
from harness.runner import HostCapacity
solve = ReActAdapter.solve
n = 0
def interrupt(self, task, ctx):
    global n
    n += 1
    if n == 3:
        Path(sys.argv[1], "stale").write_text(ctx.sandbox.container_id)
        os._exit(71)
    return solve(self,task,ctx)
ReActAdapter.solve = interrupt
plan = plan_experiment(Path("experiments/smoke.yaml"),concurrency_override=1)
run_plan(plan, sys.argv[2], runs_dir=Path(sys.argv[1]), host_capacity=HostCapacity(4096,2,4096))
"""
    plan = plan_experiment(Path("experiments/smoke.yaml"), concurrency_override=1)
    stale = tmp_path / "stale"
    with ContainerSandbox(
        ContainerConfig("eval-harness-react:base", ResourceLabels(run + "-active", "agent"))
    ) as active:
        try:
            proc = subprocess.run([sys.executable, "-c", child, str(tmp_path), run], timeout=180)
            assert proc.returncode == 71
            saved = json.loads((directory / "manifest.json").read_text())
            records = list(directory.rglob("record.json"))
            assert len(records) == 2
            before = {p: p.read_bytes() for p in records}
            assert [len(h.attempts) for h in read_histories(directory, saved)] == [1, 1, 1, 0]
            result = run_plan(
                plan, run, runs_dir=tmp_path, resume=True, host_capacity=HostCapacity(4096, 2, 4096)
            )
            assert not result.worker_errors
            assert [e.identity.attempt_number for e in result.completed] == [2, 1]
            assert {p: p.read_bytes() for p in records} == before
            assert all(h.selected.outcome == "passed" for h in read_histories(directory, saved))
            assert not run_plan(
                plan, run, runs_dir=tmp_path, resume=True, host_capacity=HostCapacity(4096, 2, 4096)
            ).completed
            assert subprocess.run(["docker", "inspect", stale.read_text()], timeout=30).returncode
            assert active.exec(["true"], timeout_s=10).returncode == 0
        finally:
            if stale.exists():
                subprocess.run(["docker", "rm", "-f", stale.read_text()], timeout=30)
    summary = summarize(load_arm(directory, "react"))
    assert summary.valid == summary.planned == 4 and summary.score.mean == 1.0
    assert summary.attempt_outcomes["interrupted"] == 1
    source = result.completed[0]
    upstream = Mock(side_effect=AssertionError("unexpected upstream call"))
    limiter = RateLimiter(rpm=1, sleep=lambda _: pytest.fail("quota wait"))
    limiter.acquire(estimated_input_tokens=2, max_output_tokens=3)
    counters = limiter.active_requests, limiter.active_tokens
    replay = replay_attempt(
        source.identity, "derived", runs_dir=tmp_path, limiter=limiter, dispatch=upstream
    )
    assert (limiter.active_requests, limiter.active_tokens) == counters
    upstream.assert_not_called()
    assert replay.submission == source.submission
    assert replay.record.outcome == source.record.outcome == "passed"
    usage = replay.record.result.usage
    assert usage.upstream_requests == 0 and usage.replay_hits == 2
    assert usage.prompt_tokens == source.record.result.usage.prompt_tokens
    assert usage.completion_tokens == source.record.result.usage.completion_tokens
    assert replay.record.durations["active_s"] == pytest.approx(source.record.durations["active_s"])
    import harness.adapters.react as react

    monkeypatch.setattr(react, "_dispatch_tool", lambda *a, **kw: ("changed", False))
    with pytest.raises(ReplayError, match="event 5: tool_result"):
        replay_attempt(source.identity, "diverged", runs_dir=tmp_path)
    assert not list((tmp_path / "diverged").rglob("record.json"))
