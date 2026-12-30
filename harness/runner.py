"""Single-attempt execution lifecycle (T1.7.1–T1.7.2)."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from harness.sandbox import ContainerSandbox, ResourceLabels
from harness.scorers.coding import InvalidSubmission, _read_regular_tree, collect_submission
from harness.types import (
    LLM,
    Adapter,
    AgentResult,
    Grade,
    Limits,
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
    """Outputs of a single attempt prior to T1.7.3 outcome classification."""

    identity: AttemptIdentity
    agent_result: AgentResult | None
    submission: Submission | None
    grade: Grade | None
    error_stage: str | None = None
    error_message: str | None = None


class _RunnerTrialContext:
    def __init__(self, sandbox: ContainerSandbox, llm: LLM) -> None:
        self.sandbox = sandbox
        self.llm = llm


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
) -> AttemptExecution:
    """Create an isolated workspace, run the solver, collect outputs, and score them.

    Setup exceptions always trigger agent container cleanup before propagating.
    The agent container is removed during collection before the fresh grader runs.
    """
    starter_files = _read_regular_tree(task_dir / "starter")
    public_task = task.to_public(limits=limits)
    labels = identity.to_labels(role="agent")

    agent_result: AgentResult | None = None
    submission: Submission | None = None

    with agent_factory(labels) as agent:
        # 1. Stage trusted starter workspace. Any error tears down the container via __exit__.
        agent.stage_files(starter_files)

        # 2. Run the injected adapter against the sandbox and LLM.
        ctx = _RunnerTrialContext(agent, llm)
        agent_result = adapter.solve(public_task, ctx)

        # 3. Collect validated outputs (consumes and removes the agent container).
        try:
            submission = collect_submission(
                task,
                agent,
                final_answer=agent_result.final_answer,
            )
        except InvalidSubmission as exc:
            return AttemptExecution(
                identity=identity,
                agent_result=agent_result,
                submission=None,
                grade=Grade(correctness=False, reason="invalid_submission"),
                error_stage="collect",
                error_message=str(exc),
            )

    # 4. Score in a fresh grader only after the agent container is gone.
    grade = scorer.score(task, submission)
    return AttemptExecution(
        identity=identity,
        agent_result=agent_result,
        submission=submission,
        grade=grade,
    )
