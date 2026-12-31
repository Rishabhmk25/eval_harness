"""Single-attempt execution lifecycle."""

from __future__ import annotations

import hashlib
import os
import shutil
import threading
import time
from collections import deque
from collections.abc import Callable
from concurrent.futures import Future, ThreadPoolExecutor, wait
from dataclasses import dataclass, replace
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from harness.artifacts import AttemptWriter, ReplayError
from harness.budgets import AttemptLimitExceeded, RecoveryError
from harness.budgets import RunCeilingExceeded as RunCeilingExceeded
from harness.llm import LLMError
from harness.planner import ExperimentManifest, PlannedTrial
from harness.ratelimit import DailyQuotaExceeded
from harness.sandbox import ContainerSandbox, DockerError, ResourceLabels
from harness.scorers.coding import InvalidSubmission, _read_regular_tree, collect_submission
from harness.scorers.tools import ToolSession
from harness.types import (
    LLM,
    Adapter,
    AgentResult,
    Attempt,
    Event,
    Grade,
    Limits,
    Outcome,
    Scorer,
    Submission,
    Task,
)


@dataclass(frozen=True)
class AttemptIdentity:
    """Unique identity for one physical execution attempt."""

    run_id: str
    arm_id: str
    task_key: str
    repeat: int
    attempt_number: int

    @property
    def trial_key(self) -> str:
        return f"{self.run_id}/{self.arm_id}/{self.task_key}/{self.repeat}"

    @property
    def attempt_key(self) -> str:
        return f"{self.trial_key}/attempt-{self.attempt_number}"

    def to_labels(self, *, role: str = "agent") -> ResourceLabels:
        return ResourceLabels(
            run_id=self.run_id,
            role=role,
            arm_id=self.arm_id,
            task_key=self.task_key,
            repeat=self.repeat,
            attempt_number=self.attempt_number,
        )

    def to_dict(self) -> dict[str, Any]:
        return {
            "run_id": self.run_id,
            "arm_id": self.arm_id,
            "task_key": self.task_key,
            "repeat": self.repeat,
            "attempt_number": self.attempt_number,
        }


@dataclass(frozen=True)
class AttemptExecution:
    """Observed execution evidence and the resulting attempt record."""

    identity: AttemptIdentity
    agent_result: AgentResult | None
    submission: Submission | None
    grade: Grade | None
    error_stage: str | None = None
    error_message: str | None = None
    exit_code: int | None = None
    runner_stop_signal: str | None = None
    oom_killed: bool | None = None
    infra_reason: str | None = None
    limit_reason: str | None = None
    solver_crashed: bool = False
    record: Attempt | None = None


def classify_attempt(execution: AttemptExecution) -> Attempt:
    """Decide from observed evidence only. A diagnostic grade is secondary."""
    result, grade = execution.agent_result, execution.grade
    stop = result.stop_reason if result else None
    limit = execution.limit_reason
    if limit is None and stop in {
        "max_model_calls",
        "max_tokens",
        "active_timeout",
        "hard_timeout",
        "timeout",
    }:
        limit = stop
    outcome: Outcome | None
    budget: bool | None = None
    correct = grade.correctness if grade else None
    reason: str
    if execution.infra_reason and execution.error_stage not in ("collect", "grade"):
        outcome, reason = "infra_error", execution.infra_reason
    elif limit or execution.oom_killed:
        outcome, reason, budget = "limit_exceeded", limit or "agent_memory_limit", False
    elif execution.exit_code in (137, -9) or stop == "unknown_termination":
        outcome, reason = None, "unknown_termination"
    elif execution.solver_crashed or stop in ("agent_crash", "crash") or execution.exit_code:
        outcome, reason = "agent_crash", "agent_crash"
    elif execution.infra_reason:
        outcome, reason = "infra_error", execution.infra_reason
    elif grade and grade.reason == "unknown_termination":
        outcome, reason = None, "unknown_termination"
    elif stop == "missing_output":
        outcome, reason, budget, correct = "wrong_answer", "missing_output", True, False
    elif result is None or stop not in ("final_answer", "completed", "finished"):
        outcome, reason = None, "unknown_termination"
    elif execution.submission is None and grade is None:
        outcome, reason, budget = "wrong_answer", "missing_submission", True
        correct = False
    elif grade is None or correct is None:
        outcome, reason = "infra_error", grade.reason if grade else "missing_grade"
    elif execution.submission is None or not correct:
        outcome, budget = "wrong_answer", True
        reason = grade.reason if not correct else "missing_submission"
        correct = False
    else:
        outcome, reason, budget = "passed", grade.reason, True
    evidence = dict(grade.evidence) if grade else {}
    if grade:
        evidence["grade_reason"] = grade.reason
    evidence.update(
        agent_exit_code=execution.exit_code,
        runner_stop_signal=execution.runner_stop_signal,
        agent_oom_killed=execution.oom_killed,
        infra_reason=execution.infra_reason,
    )
    return Attempt(
        identity=execution.identity.to_dict(),
        outcome=outcome,
        reason_code=reason,
        correctness=correct,
        within_budget=budget,
        result=result,
        scorer_evidence=evidence,
        error_stage=execution.error_stage,
    )


class _RunnerTrialContext:
    def __init__(self, sandbox: ContainerSandbox, llm: LLM) -> None:
        self.output_hashes: dict[str, str | None] = {}
        self.remaining: Callable[[], float] = lambda: float("inf")
        self.invoke_tool: Callable[[str, str, dict[str, Any]], dict[str, Any]] | None = None
        self.sandbox = sandbox
        self.llm = llm
        self.emit_event: Callable[[Event], None] | None = None
        self.attempt_key: str | None = None


def run_single_attempt(
    identity: AttemptIdentity,
    task: Task,
    task_dir: Path,
    adapter: Adapter,
    llm: LLM,
    agent_factory: Callable[[ResourceLabels], ContainerSandbox],
    scorer: Scorer,
    *,
    limits: Limits | None = None,
    runs_dir: Path | None = None,
    writer: AttemptWriter | None = None,
    config_hash: str = "",
    git_commit: str = "",
) -> AttemptExecution:
    """Execute one attempt, optionally committing private artifacts under runs_dir."""
    if task.task_key != identity.task_key:
        raise ValueError("Attempt identity does not match task")
    if writer and (writer.identity != identity or runs_dir is not None):
        raise ValueError("Expected one writer for the supplied attempt")
    clock = writer.clock if writer else time.monotonic
    start = writer.start if writer else clock()
    started = datetime.now(UTC).isoformat()
    if runs_dir is not None:
        writer = AttemptWriter(runs_dir, identity, start)
    stage = "setup"
    active: float | None = None
    solve_start = solve_end = None
    result = None
    submission = None
    grade = None
    infra = None
    limit = None
    crashed = False
    message = None
    if writer:
        writer.stage(stage)
    try:
        starter = _read_regular_tree(task_dir / "starter")
        session = ToolSession(task_dir) if task.scorer == "tools" else None
        public = task.to_public(
            limits=limits, public_tools=tuple(session.schemas) if session else ()
        )
        with agent_factory(identity.to_labels()) as agent:
            agent.stage_files(starter)
            ctx = _RunnerTrialContext(agent, llm)
            ctx.output_hashes = {
                name: hashlib.sha256(starter[name]).hexdigest() if name in starter else None
                for name in task.output_files
            }
            if session:
                ctx.invoke_tool = session.invoke_tool
            if writer:
                ctx.emit_event = writer.event
                ctx.attempt_key = identity.attempt_key
            stage = "solve"
            if writer:
                writer.stage(stage)
            solving = clock()
            solve_start = solving - start
            if limits:
                hard = start + limits.hard_timeout_s
                active_end = solving + limits.active_timeout_s
                deadline = min(hard, active_end)

                def remaining() -> float:
                    now = clock()
                    if now >= hard:
                        raise AttemptLimitExceeded("hard_timeout")
                    if now >= active_end:
                        raise AttemptLimitExceeded("active_timeout")
                    return deadline - now

                ctx.remaining = remaining
                remaining()
                setter = getattr(llm, "set_deadline", None)
                if setter:
                    setter(deadline, "hard_timeout" if hard <= active_end else "active_timeout")
                if isinstance(agent, ContainerSandbox):
                    agent.remaining = remaining
            try:
                result = adapter.solve(public, ctx)
            except (
                AttemptLimitExceeded,
                DockerError,
                LLMError,
                OSError,
                ReplayError,
                RecoveryError,
                DailyQuotaExceeded,
                RunCeilingExceeded,
            ):
                raise
            except Exception as exc:
                crashed = True
                message = type(exc).__name__
            finally:
                if writer:
                    writer.solver_finished()
                solve_end = clock() - start
                active = solve_end - solve_start
            if isinstance(agent, ContainerSandbox):
                agent.remaining = None
            if limits and active > limits.active_timeout_s:
                limit = "active_timeout"
            if limits and solve_end > limits.hard_timeout_s:
                limit = "hard_timeout"
            if result and limits:
                usage = result.usage
                if usage.model_calls is not None and usage.model_calls > limits.max_model_calls:
                    limit = limit or "max_model_calls"
                if usage.prompt_tokens is not None and usage.completion_tokens is not None:
                    if usage.prompt_tokens + usage.completion_tokens > limits.max_tokens:
                        limit = limit or "max_tokens"
            if result is not None:
                stage = "collect"
                if writer:
                    writer.stage(stage)
                submission = collect_submission(task, agent, final_answer=result.final_answer)
        if submission is not None:
            if writer:
                writer.outputs(submission)
            stage = "grade"
            if writer:
                writer.stage(stage)
            try:
                grade = (
                    session.grade(submission.final_answer)
                    if session
                    else scorer.score(task, submission)
                )
            except OSError as exc:
                # A failed diagnostic grade cannot replace an earlier solver limit.
                infra = message = type(exc).__name__
    except (ReplayError, RecoveryError, DailyQuotaExceeded, RunCeilingExceeded):
        raise
    except AttemptLimitExceeded as exc:
        limit = str(exc)
    except InvalidSubmission as exc:
        grade = Grade(False, "invalid_submission")
        message = str(exc)
    except (DockerError, LLMError) as exc:
        infra = type(exc).__name__
        message = infra
    except Exception as exc:
        if isinstance(exc, OSError) or (stage == "setup" and not writer):
            raise
        infra = type(exc).__name__
        message = infra

    execution = AttemptExecution(
        identity,
        result,
        submission,
        grade,
        error_stage=stage
        if message
        else ("grade" if grade and grade.correctness is None else None),
        error_message=message,
        infra_reason=infra,
        limit_reason=limit,
        solver_crashed=crashed,
    )
    record = replace(
        classify_attempt(execution),
        config_hash=config_hash,
        git_commit=git_commit,
        timestamps={"started": started, "finished": datetime.now(UTC).isoformat()},
        durations={
            "wall_s": clock() - start,
            "active_s": active,
            "solve_start_s": solve_start,
            "solve_end_s": solve_end,
        },
    )
    if writer:
        writer.finish(record, grade)
    return replace(execution, record=record)


class CapacityError(ValueError):
    """Raised when a frozen experiment plan exceeds single-host RAM, CPU, or disk headroom."""


_AGENT_MEMORY_MIB = 2048
_GRADER_MEMORY_MIB = 1024
_GATEWAY_MEMORY_MIB = 512
_HOST_RAM_HEADROOM_MIB = 2048
_HOST_DISK_HEADROOM_MIB = 2048
_DEFAULT_ATTEMPT_DISK_MIB = 16


@dataclass(frozen=True)
class HostCapacity:
    """Snapshot of available host resources used before launching workers."""

    available_ram_mib: int
    logical_cpus: int
    free_disk_mib: int


def probe_host_capacity(runs_dir: Path = Path("runs")) -> HostCapacity:
    """Read available RAM, logical CPUs, and free disk space on the current Linux host."""
    available_ram_mib = 0
    meminfo = Path("/proc/meminfo")
    if meminfo.is_file():
        for line in meminfo.read_text(encoding="utf-8").splitlines():
            if line.startswith("MemAvailable:"):
                available_ram_mib = int(line.split()[1]) // 1024
                break
    logical_cpus = os.cpu_count() or 1
    target = runs_dir if runs_dir.exists() else runs_dir.parent
    if not target.exists():
        target = Path(".")
    free_disk_mib = shutil.disk_usage(target).free // (1024 * 1024)
    return HostCapacity(
        available_ram_mib=available_ram_mib,
        logical_cpus=logical_cpus,
        free_disk_mib=free_disk_mib,
    )


def check_host_capacity(
    *,
    concurrency: int,
    remaining_attempts: int,
    has_gateway: bool = False,
    capacity: HostCapacity,
    largest_pilot_attempt_mib: int = 0,
) -> None:
    """Validate frozen concurrency against the section 1 single-host resource profile."""
    if concurrency < 1:
        raise CapacityError(f"concurrency must be >= 1, got {concurrency}")

    gateway_mem = _GATEWAY_MEMORY_MIB if has_gateway else 0
    per_worker_mem = max(_AGENT_MEMORY_MIB, _GRADER_MEMORY_MIB)
    required_ram = concurrency * per_worker_mem + gateway_mem + _HOST_RAM_HEADROOM_MIB
    if required_ram > capacity.available_ram_mib:
        usable = max(0, capacity.available_ram_mib - gateway_mem - _HOST_RAM_HEADROOM_MIB)
        suggested = usable // per_worker_mem
        raise CapacityError(
            f"Insufficient RAM for concurrency={concurrency}: requires {required_ram} MiB, "
            f"available {capacity.available_ram_mib} MiB (suggested max concurrency: {suggested})"
        )

    reserved_cpus = 1 + (1 if has_gateway else 0)
    max_cpu_workers = max(0, capacity.logical_cpus - reserved_cpus)
    if concurrency > max_cpu_workers:
        raise CapacityError(
            f"Insufficient CPU headroom for concurrency={concurrency}: "
            f"{capacity.logical_cpus} logical CPUs with {reserved_cpus} reserved "
            f"(suggested max concurrency: {max_cpu_workers})"
        )

    per_attempt_disk = max(_DEFAULT_ATTEMPT_DISK_MIB, 2 * max(0, largest_pilot_attempt_mib))
    required_disk = _HOST_DISK_HEADROOM_MIB + max(0, remaining_attempts) * per_attempt_disk
    if required_disk > capacity.free_disk_mib:
        raise CapacityError(
            f"Insufficient disk headroom: requires {required_disk} MiB, "
            f"free {capacity.free_disk_mib} MiB"
        )


@dataclass(frozen=True)
class RunResult:
    """Summary of one worker-pool execution of a frozen ``ExperimentManifest``."""

    completed: tuple[AttemptExecution, ...]
    pending: tuple[PlannedTrial, ...]
    worker_errors: tuple[tuple[PlannedTrial, BaseException], ...]
    stop_reason: str | None = None


def run_experiment(
    manifest: ExperimentManifest,
    execute_trial: Callable[[PlannedTrial], AttemptExecution],
    *,
    host_capacity: HostCapacity | None = None,
    has_gateway: bool = False,
    largest_pilot_attempt_mib: int = 0,
    ceiling_check: Callable[[], str | None] | None = None,
) -> RunResult:
    """Execute planned trials up to frozen concurrency with host capacity and quota stops.

    One worker crashing never cancels unrelated scheduled trials.
    When a daily or shared run ceiling is reached, scheduling halts immediately,
    active workers drain, and unstarted trials remain ``pending`` with no fabricated outcome.
    """
    capacity = host_capacity if host_capacity is not None else probe_host_capacity()
    remaining_attempts = len(manifest.trials) * manifest.policy.max_attempts
    check_host_capacity(
        concurrency=manifest.policy.concurrency,
        remaining_attempts=remaining_attempts,
        has_gateway=has_gateway,
        capacity=capacity,
        largest_pilot_attempt_mib=largest_pilot_attempt_mib,
    )

    completed: list[AttemptExecution] = []
    pending: list[PlannedTrial] = []
    worker_errors: list[tuple[PlannedTrial, BaseException]] = []
    stop_reason: str | None = None
    stop_event = threading.Event()
    lock = threading.Lock()

    def _run_one(trial: PlannedTrial) -> AttemptExecution | None:
        nonlocal stop_reason
        try:
            execution = execute_trial(trial)
            if execution.infra_reason in ("ModelDriftError", "PermanentLLMError"):
                with lock:
                    stop_reason = execution.infra_reason
                    stop_event.set()
            return execution
        except (DailyQuotaExceeded, RunCeilingExceeded) as exc:
            with lock:
                if stop_reason is None:
                    stop_reason = type(exc).__name__
            stop_event.set()
            return None

        except (OSError, RecoveryError, ReplayError):
            stop_event.set()
            raise

    in_flight: dict[Future[AttemptExecution | None], PlannedTrial] = {}
    with ThreadPoolExecutor(max_workers=manifest.policy.concurrency) as pool:
        trials = deque(manifest.trials)
        while trials or in_flight:
            while (
                trials and len(in_flight) < manifest.policy.concurrency and not stop_event.is_set()
            ):
                reason = ceiling_check() if ceiling_check else None
                if reason:
                    stop_reason = stop_reason or reason
                    stop_event.set()
                    break
                trial = trials.popleft()
                in_flight[pool.submit(_run_one, trial)] = trial
            if not in_flight:
                break
            finished, _ = wait(in_flight, return_when="FIRST_COMPLETED")
            for future in finished:
                trial = in_flight.pop(future)
                try:
                    result = future.result()
                except (OSError, RecoveryError, ReplayError):
                    raise
                except Exception as exc:
                    worker_errors.append((trial, exc))
                else:
                    if result is not None:
                        completed.append(result)
        pending.extend(trials)

    return RunResult(tuple(completed), tuple(pending), tuple(worker_errors), stop_reason)
