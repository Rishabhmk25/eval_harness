"""Built-in ReAct adapter behind ``Adapter.solve`` (T1.6)."""

from __future__ import annotations

import hashlib
import json
import math
import time
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from harness.budgets import AttemptLimitExceeded
from harness.events import argument_digest
from harness.experiments_m7 import LoopReminderController
from harness.sandbox import DockerError
from harness.types import AgentResult, Event, PublicTask, TrialContext, Usage

REACT_TOOLS: tuple[dict[str, Any], ...] = (
    {
        "type": "function",
        "function": {
            "name": "read_file",
            "description": "Read a UTF-8 text file from the workspace.",
            "parameters": {
                "type": "object",
                "properties": {"path": {"type": "string"}},
                "required": ["path"],
                "additionalProperties": False,
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "write_file",
            "description": "Write UTF-8 text to a file in the workspace.",
            "parameters": {
                "type": "object",
                "properties": {
                    "path": {"type": "string"},
                    "text": {"type": "string"},
                },
                "required": ["path", "text"],
                "additionalProperties": False,
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "run_command",
            "description": "Execute a command argv list inside the sandbox.",
            "parameters": {
                "type": "object",
                "properties": {
                    "argv": {"type": "array", "items": {"type": "string"}},
                    "timeout_s": {"type": "number"},
                },
                "required": ["argv"],
                "additionalProperties": False,
            },
        },
    },
)


@dataclass(frozen=True)
class _CallCtx:
    call_id: str
    request_seq: int


@dataclass(frozen=True)
class ReActConfig:
    max_model_calls: int = 10
    max_tokens: int | None = None
    default_command_timeout_s: float = 30.0
    system_prompt: str = (
        "You are a coding agent working inside an isolated workspace. "
        "Use read_file, write_file, and run_command to solve the task. "
        "Reply with a concise final answer when done."
    )


def _add_usage_count(current: int | None, delta: int | None) -> int | None:
    if current is None or delta is None:
        return None
    return current + delta


def _dispatch_tool(
    name: str,
    raw_args: Any,
    ctx: TrialContext,
    *,
    call_id: str,
    default_timeout_s: float,
    written: dict[str, str],
) -> tuple[str, bool]:
    """Execute one tool call against ``ctx.sandbox`` and return ``(content, is_error)``."""
    if isinstance(raw_args, str):
        try:
            args = json.loads(raw_args)
        except json.JSONDecodeError as exc:
            return f"error: malformed JSON arguments: {exc}", True
    elif isinstance(raw_args, dict):
        args = raw_args
    else:
        return "error: tool arguments must be a JSON object", True

    if not isinstance(args, dict):
        return "error: tool arguments must decode to an object", True

    try:
        invoke = getattr(ctx, "invoke_tool", None)
        if invoke:
            response = invoke(call_id, name, args)
            return json.dumps(response, sort_keys=True), not response.get("ok", False)
        if name == "read_file":
            path = args.get("path")
            if not isinstance(path, str) or not path:
                return "error: read_file requires non-empty string 'path'", True
            return ctx.sandbox.read_file(path), False

        if name == "write_file":
            path = args.get("path")
            text = args.get("text")
            if not isinstance(path, str) or not path:
                return "error: write_file requires non-empty string 'path'", True
            if not isinstance(text, str):
                return "error: write_file requires string 'text'", True
            ctx.sandbox.write_file(path, text)
            written[path] = "sha256:" + hashlib.sha256(text.encode("utf-8")).hexdigest()
            return f"ok: wrote {len(text)} chars to {path}", False

        if name == "run_command":
            argv = args.get("argv")
            if not isinstance(argv, list) or not argv or not all(isinstance(x, str) for x in argv):
                return "error: run_command requires non-empty list[str] 'argv'", True
            timeout_raw = args.get("timeout_s", default_timeout_s)
            if isinstance(timeout_raw, bool) or not isinstance(timeout_raw, (int, float)):
                return "error: run_command 'timeout_s' must be a positive number", True
            timeout_s = float(timeout_raw)
            if not math.isfinite(timeout_s) or timeout_s <= 0:
                return "error: run_command 'timeout_s' must be positive", True
            remaining = getattr(ctx, "remaining", None)
            res = ctx.sandbox.run(argv, min(timeout_s, remaining()) if remaining else timeout_s)
            return json.dumps(
                {
                    "exit_code": res.exit_code,
                    "stdout": res.stdout,
                    "stderr": res.stderr,
                    "stdout_truncated": res.stdout_truncated,
                    "stderr_truncated": res.stderr_truncated,
                    "timed_out": res.timed_out,
                }
            ), False

        return f"error: unknown tool {name!r}", True
    except AttemptLimitExceeded:
        raise
    except Exception as exc:  # Tool errors are returned to the model for recovery.
        return f"error: {type(exc).__name__}: {exc}", True


class ReActAdapter:
    """Single ReAct loop runnable against any injected ``TrialContext``."""

    def __init__(
        self,
        config: ReActConfig | None = None,
        *,
        loop_reminder: bool = False,
        call_budget_notice: bool = False,
        detailed: bool = True,
        attempt_key: str = "local",
        clock: Callable[[], float] = time.monotonic,
        on_event: Callable[[Event], None] | None = None,
    ) -> None:
        self.config = config or ReActConfig()
        self.loop_reminder = loop_reminder
        self.call_budget_notice = call_budget_notice
        self.detailed = detailed
        self.attempt_key = attempt_key
        self._clock = clock
        self._on_event = on_event

    def solve(self, task: PublicTask, ctx: TrialContext) -> AgentResult:
        max_calls = (
            task.limits.max_model_calls if task.limits is not None else self.config.max_model_calls
        )
        max_tokens = task.limits.max_tokens if task.limits is not None else self.config.max_tokens

        system_content = (
            "Use the scenario tools in the requested order."
            if getattr(ctx, "invoke_tool", None)
            else self.config.system_prompt
        )
        if self.call_budget_notice:
            call_word = "model call" if max_calls == 1 else "model calls"
            system_content += (
                f" You have at most {max_calls} {call_word} total. "
                "Calling tools on your final call ends the attempt over budget; "
                "reply with a final answer without tool calls on or before your final call."
            )
        messages: list[dict[str, Any]] = [
            {"role": "system", "content": system_content},
            {"role": "user", "content": task.prompt},
        ]
        tools = ([] if getattr(ctx, "invoke_tool", None) else list(REACT_TOOLS)) + list(
            task.public_tools
        )

        emit_event = getattr(ctx, "emit_event", None)
        attempt_key = getattr(ctx, "attempt_key", None) or self.attempt_key
        start_time = self._clock()
        seq = 0
        iterations = 0
        model_calls = 0
        upstream_requests: int | None = 0
        replay_hits = 0
        tool_calls_count = 0
        prompt_tokens: int | None = 0
        completion_tokens: int | None = 0
        written: dict[str, str] = {}
        last_answer: str | None = None
        stop_reason = "max_model_calls"
        reminder = LoopReminderController(enabled=self.loop_reminder)
        hashes = getattr(ctx, "output_hashes", {})

        def changed(name: str, args: Any, error: bool) -> bool:
            if not self.detailed or error:
                return False
            if name == "write_file":
                path = args["path"]
                if path not in task.output_files:
                    return False
                new = hashlib.sha256(args["text"].encode()).hexdigest()
                old = hashes.get(path)
                hashes[path] = new
                return bool(old != new)
            if name != "run_command":
                return False
            edited = False
            for path in task.output_files:
                try:
                    current: str | None = hashlib.sha256(
                        ctx.sandbox.read_file(path).encode()
                    ).hexdigest()
                except (FileNotFoundError, KeyError, UnicodeError):
                    current = None
                except DockerError as exc:
                    if exc.returncode != 65:
                        raise
                    current = None
                edited |= hashes.get(path) != current
                hashes[path] = current
            return edited

        def emit(
            kind: str,
            summary: str,
            *,
            call_id: str | None = None,
            payload_ref: str | None = None,
            **details: Any,
        ) -> None:
            nonlocal seq
            if self._on_event is None and emit_event is None:
                return
            seq += 1
            elapsed_ms = max(0.0, (self._clock() - start_time) * 1000.0)
            event = Event(
                attempt_key=attempt_key,
                seq=seq,
                elapsed_ms=elapsed_ms,
                kind=kind,
                source="adapter",
                call_id=call_id,
                summary=summary,
                payload_ref=payload_ref,
                **(details if self.detailed else {}),
            )
            if emit_event:
                emit_event(event)
            if self._on_event:
                self._on_event(event)

        remaining = getattr(ctx, "remaining", None)
        while model_calls < max_calls:
            if remaining:
                remaining()
            if (
                max_tokens is not None
                and prompt_tokens is not None
                and completion_tokens is not None
                and (prompt_tokens + completion_tokens) >= max_tokens
            ):
                stop_reason = "max_tokens"
                emit("limit_reached", "Token limit reached before next model call")
                break

            iterations += 1
            model_calls += 1
            call_id = f"{attempt_key}:call-{model_calls}"
            call_ctx = _CallCtx(call_id=call_id, request_seq=model_calls)
            emit("model_request", f"Request #{model_calls}", call_id=call_id)

            reply = ctx.llm.chat(messages, tools, call_ctx)
            prompt_tokens = _add_usage_count(prompt_tokens, reply.usage.prompt_tokens)
            completion_tokens = _add_usage_count(completion_tokens, reply.usage.completion_tokens)
            upstream_requests = _add_usage_count(upstream_requests, reply.usage.upstream_requests)

            replay_hits += reply.usage.replay_hits or 0
            assistant_msg = dict(reply.message)
            messages.append(assistant_msg)
            content = assistant_msg.get("content")
            if isinstance(content, str):
                last_answer = content

            requested_tools = assistant_msg.get("tool_calls") or []
            usage = reply.usage
            tokens = (
                usage.prompt_tokens + usage.completion_tokens
                if usage.prompt_tokens is not None and usage.completion_tokens is not None
                else None
            )
            emit(
                "model_response",
                f"Response #{model_calls} ({len(requested_tools)} tool calls)",
                call_id=call_id,
                tokens=tokens,
            )

            if not requested_tools:
                stop_reason = "final_answer"
                break

            notice = None
            for tc in requested_tools:
                if remaining:
                    remaining()
                tool_calls_count += 1
                tc_id = str(tc.get("id", f"missing-id-{tool_calls_count}"))
                fn = tc.get("function") if isinstance(tc, dict) else None
                name = str(fn.get("name", "")) if isinstance(fn, dict) else ""
                raw_args = fn.get("arguments") if isinstance(fn, dict) else None

                result_text, is_error = _dispatch_tool(
                    name,
                    raw_args,
                    ctx,
                    call_id=tc_id,
                    default_timeout_s=self.config.default_command_timeout_s,
                    written=written,
                )
                try:
                    args = json.loads(raw_args) if isinstance(raw_args, str) else raw_args
                except ValueError:
                    args = raw_args
                edited = changed(name, args, is_error)
                result_hash = hashlib.sha256(result_text.encode()).hexdigest()
                exit_code = None
                if name == "run_command" and not is_error:
                    exit_code = json.loads(result_text)["exit_code"]
                invalid = is_error and (
                    result_text.startswith(("error: malformed", "error: unknown", "error: tool"))
                    or " requires " in result_text
                    or "invalid call" in result_text
                    or "timeout_s must" in result_text
                )
                trigger = reminder.observe(
                    tool_name=name,
                    arguments=args,
                    result_digest=result_hash,
                    workspace_changed=edited,
                )
                notice = notice or trigger
                emit(
                    "tool_result",
                    f"{name or 'unknown'} ({'error' if is_error else 'ok'})",
                    call_id=tc_id,
                    payload_ref=result_hash,
                    argument_hash=argument_digest(args),
                    exit_code=exit_code,
                    invalid=invalid,
                    edited=edited,
                )
                messages.append(
                    {
                        "role": "tool",
                        "tool_call_id": tc_id,
                        "name": name,
                        "content": result_text,
                    }
                )

            if notice and model_calls < max_calls:
                messages.append({"role": "user", "content": notice})
                emit("loop_reminder", notice)
            if self.call_budget_notice and model_calls < max_calls:
                calls_left = max_calls - model_calls
                if calls_left == 1:
                    budget_msg = (
                        "Call budget: 1 model call remaining (your final call). "
                        "Do not call tools; reply with your final answer to finish within budget."
                    )
                else:
                    budget_msg = f"Call budget: {calls_left} of {max_calls} model calls remaining."
                messages.append({"role": "user", "content": budget_msg})
                emit("budget_notice", budget_msg)
            if model_calls >= max_calls:
                stop_reason = "max_model_calls"
                emit("limit_reached", "Model call limit reached after tool turn")
                break

        return AgentResult(
            final_answer=last_answer,
            stop_reason=stop_reason,
            iterations=iterations,
            usage=Usage(
                prompt_tokens=prompt_tokens,
                completion_tokens=completion_tokens,
                model_calls=model_calls,
                upstream_requests=upstream_requests,
                tool_calls=tool_calls_count,
                replay_hits=replay_hits,
                source="replay" if replay_hits else "adapter",
            ),
            output_manifest=written,
        )
