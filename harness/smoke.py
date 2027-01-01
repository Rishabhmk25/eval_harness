"""Manual one-task live compatibility check using T1.7 directly (T1.8)."""

from __future__ import annotations

import argparse
import json
import time
import uuid
from collections.abc import Callable, Sequence
from contextlib import nullcontext
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from harness.adapters.react import ReActAdapter, ReActConfig
from harness.budgets import AttemptLimitExceeded
from harness.llm import (
    ConfigError,
    OpenAICompatibleLLM,
    RetryPolicy,
    load_provider_config,
    resolve_provider_api_key,
)
from harness.ratelimit import AccountBusyError, live_account
from harness.runner import AttemptExecution, AttemptIdentity, run_single_attempt
from harness.sandbox import ContainerConfig, ContainerSandbox, ResourceLabels
from harness.scorers.coding import CodingScorer
from harness.tasks import load_task
from harness.types import LLM, CallContext, Limits, Reply

SMOKE_MAX_ATTEMPTS = 1
SMOKE_DEADLINE_S = 90.0
SMOKE_MAX_LOGICAL_CALLS = 4
SMOKE_MAX_TRANSMISSIONS = 4
SMOKE_MAX_OUTPUT_TOKENS = 1_024
SMOKE_MAX_TOTAL_TOKENS = 12_000


class SmokeLimitExceeded(AttemptLimitExceeded):
    """Raised before dispatching a call that would violate T1.8.2 ceilings."""


@dataclass
class SmokeBudgetLimiter:
    """Enforces T1.8.2 ceilings before each logical call or upstream transmission."""

    max_logical_calls: int = SMOKE_MAX_LOGICAL_CALLS
    max_transmissions: int = SMOKE_MAX_TRANSMISSIONS
    max_output_tokens: int = SMOKE_MAX_OUTPUT_TOKENS
    max_total_tokens: int = SMOKE_MAX_TOTAL_TOKENS
    logical_calls: int = 0
    transmissions: int = 0
    reserved_tokens: int = 0
    spent_tokens: int = 0

    def reserve_call(self, *, estimated_input_tokens: int) -> None:
        if self.logical_calls + 1 > self.max_logical_calls:
            raise SmokeLimitExceeded(f"Logical call limit exceeded ({self.max_logical_calls})")
        projected = (
            self.spent_tokens
            + self.reserved_tokens
            + estimated_input_tokens
            + self.max_output_tokens
        )
        if projected > self.max_total_tokens:
            raise SmokeLimitExceeded(
                f"Token reservation {projected} exceeds cap {self.max_total_tokens}"
            )
        self.logical_calls += 1

    def reserve_transmission(self, tokens: int = 0) -> None:
        if self.spent_tokens + self.reserved_tokens + tokens > self.max_total_tokens:
            raise SmokeLimitExceeded("Token reservation exceeds smoke ceiling")
        if self.transmissions + 1 > self.max_transmissions:
            raise SmokeLimitExceeded(f"Transmission limit exceeded ({self.max_transmissions})")
        self.transmissions += 1
        self.reserved_tokens += tokens

    def reconcile(self, *, total_tokens: int | None, reservation: int = 0) -> None:
        if total_tokens is not None and total_tokens >= 0:
            self.reserved_tokens -= reservation
            self.spent_tokens += total_tokens


class SmokeGuardedLLM:
    """Wraps an LLM client with T1.8.2 pre-call and pre-transmission limits."""

    def __init__(self, inner: LLM, limiter: SmokeBudgetLimiter) -> None:
        self.inner = inner
        self.limiter = limiter
        if isinstance(inner, OpenAICompatibleLLM):
            inner.before_send = limiter.reserve_transmission
            inner.after_send = lambda held, actual: limiter.reconcile(
                total_tokens=actual, reservation=held
            )
            inner.cap_output(limiter.max_output_tokens)

    def set_deadline(self, deadline: float, reason: str) -> None:
        if isinstance(self.inner, OpenAICompatibleLLM):
            self.inner.set_deadline(deadline, reason)

    def chat(
        self,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]],
        ctx: CallContext,
    ) -> Reply:
        # Conservative character-based input estimate (~4 chars/token + overhead).
        est_input = max(1, len(json.dumps([messages, tools])) // 4 + 32)
        self.limiter.reserve_call(estimated_input_tokens=est_input)
        if isinstance(self.inner, OpenAICompatibleLLM):
            return self.inner.chat(messages, tools, ctx)
        held = est_input + self.limiter.max_output_tokens
        self.limiter.reserve_transmission(held)
        reply = self.inner.chat(messages, tools, ctx)
        pt = reply.usage.prompt_tokens
        ct = reply.usage.completion_tokens
        total = (pt + ct) if (pt is not None and ct is not None) else None
        self.limiter.reconcile(total_tokens=total, reservation=held)
        return reply


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="python -m harness.smoke",
        description="Run a single capped compatibility check using T1.7 directly.",
    )
    parser.add_argument(
        "--live",
        action="store_true",
        help="Required to contact the live configured provider.",
    )
    parser.add_argument(
        "--task",
        default="practice/is_palindrome",
        help="Task key under tasks/ (default: practice/is_palindrome).",
    )
    parser.add_argument(
        "--provider",
        default="nvidia",
        help="Provider name from config/providers.yaml.",
    )
    parser.add_argument(
        "--model",
        default=None,
        help="Provider model ID (required for --live).",
    )
    parser.add_argument(
        "--providers-config",
        type=Path,
        default=Path("config/providers.yaml"),
    )
    parser.add_argument(
        "--tasks-root",
        type=Path,
        default=Path("tasks"),
    )
    parser.add_argument(
        "--runs-dir",
        type=Path,
        default=Path("runs"),
    )
    return parser


def run_smoke(
    *,
    task_key: str,
    live: bool,
    llm: LLM | None = None,
    provider: str = "nvidia",
    model: str | None = None,
    providers_config: Path = Path("config/providers.yaml"),
    tasks_root: Path = Path("tasks"),
    runs_dir: Path | None = None,
    agent_factory: Callable[[ResourceLabels], ContainerSandbox] | None = None,
    grader_factory: Callable[[], ContainerSandbox] | None = None,
    limiter: SmokeBudgetLimiter | None = None,
) -> AttemptExecution:
    """Execute one smoke attempt. Requires ``--live`` when no fake ``llm`` is injected."""
    if llm is None and not live:
        raise ConfigError(
            "Refusing to contact a live provider without --live (or inject a fake LLM)."
        )

    pack, task_id = task_key.split("/", 1)
    task_dir = tasks_root / pack / task_id
    task = load_task(task_dir)

    budget = limiter or SmokeBudgetLimiter()
    cfg = None
    if llm is None:
        if not model:
            raise ConfigError("--model is required for --live smoke checks")
        cfg = load_provider_config(providers_config, provider, model=model)

    run_id = f"smoke-{uuid.uuid4().hex[:8]}"
    if agent_factory is None:

        def _default_agent(labels: ResourceLabels) -> ContainerSandbox:
            return ContainerSandbox(ContainerConfig(image="eval-harness-react:base", labels=labels))

        agent_factory = _default_agent
    if grader_factory is None:

        def _default_grader() -> ContainerSandbox:
            return ContainerSandbox(
                ContainerConfig(
                    image="eval-harness-grader:base",
                    labels=ResourceLabels(run_id=run_id, role="grader"),
                )
            )

        grader_factory = _default_grader

    limits = Limits(
        max_model_calls=SMOKE_MAX_LOGICAL_CALLS,
        max_tokens=SMOKE_MAX_TOTAL_TOKENS,
        active_timeout_s=SMOKE_DEADLINE_S,
        hard_timeout_s=SMOKE_DEADLINE_S,
        grade_timeout_s=30.0,
    )
    identity = AttemptIdentity(
        run_id=run_id,
        arm_id="smoke-react",
        task_key=task.task_key,
        repeat=0,
        attempt_number=1,
    )
    adapter = ReActAdapter(
        ReActConfig(max_model_calls=SMOKE_MAX_LOGICAL_CALLS, max_tokens=SMOKE_MAX_TOTAL_TOKENS)
    )
    scorer = CodingScorer(task_dir, grader_factory)
    # The current provider configuration has one account per provider alias.
    ownership = (
        live_account(
            provider,
            rpm=cfg.rpm if cfg else SMOKE_MAX_TRANSMISSIONS,
            tpm=cfg.tpm if cfg else None,
            rpd=cfg.rpd if cfg else None,
            tpd=cfg.tpd if cfg else None,
            reset_timezone=cfg.reset_timezone if cfg else None,
            model=model,
        )
        if live
        else nullcontext()
    )
    with ownership as account:
        if llm is None:
            assert cfg is not None and model is not None
            llm = OpenAICompatibleLLM(
                model=model,
                config=cfg,
                api_key=resolve_provider_api_key(cfg),
                retry_policy=RetryPolicy(max_transport_attempts=SMOKE_MAX_TRANSMISSIONS),
                account_limiter=account,
                max_output_tokens=budget.max_output_tokens,
                deadline_monotonic=time.monotonic() + SMOKE_DEADLINE_S,
            )
        return run_single_attempt(
            identity,
            task,
            task_dir,
            adapter,
            SmokeGuardedLLM(llm, budget),
            agent_factory,
            scorer,
            limits=limits,
            runs_dir=runs_dir,
        )


def main(argv: Sequence[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    if not args.live:
        print(
            "Smoke check requires --live to contact a provider. Zero requests sent.",
        )
        return 2
    try:
        execution = run_smoke(
            task_key=args.task,
            live=True,
            provider=args.provider,
            model=args.model,
            providers_config=args.providers_config,
            tasks_root=args.tasks_root,
            runs_dir=args.runs_dir,
        )
    except AccountBusyError as error:
        print(error)
        return 2
    outcome = execution.record.outcome if execution.record else "interrupted"
    reason = execution.record.reason_code if execution.record else "unknown"
    detail = f" detail={execution.error_message}" if execution.error_message else ""
    print(f"smoke task={args.task} outcome={outcome} reason={reason}{detail}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
