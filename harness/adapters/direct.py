"""Single-call direct generation baseline without iterative tools (T5.2.2)."""

from __future__ import annotations

import hashlib
import json
import re
from dataclasses import dataclass

from harness.budgets import AttemptLimitExceeded
from harness.types import AgentResult, PublicTask, TrialContext, Usage

DIRECT_CAPABILITIES: dict[str, bool] = {
    "iterative_tools": False,
    "single_call": True,
}

_FENCE_RE = re.compile(r"```(?:json)?\s*\n(.*?)\n```", re.DOTALL | re.IGNORECASE)


def _extract_json_object(raw_content: str) -> dict[str, object]:
    """Parse a JSON object directly or from the first markdown code fence."""
    candidates = [raw_content.strip()]
    for match in _FENCE_RE.finditer(raw_content):
        candidates.append(match.group(1).strip())
    for candidate in candidates:
        if not candidate:
            continue
        try:
            parsed = json.loads(candidate)
        except json.JSONDecodeError:
            continue
        if isinstance(parsed, dict):
            return parsed
    return {}


@dataclass(frozen=True)
class _DirectCallContext:
    call_id: str
    request_seq: int = 1


class DirectAdapter:
    """Provides task prompt + starter context in one model call without iterative tools."""

    capabilities = DIRECT_CAPABILITIES

    def __init__(self, *, legacy: bool = False):
        self.legacy = legacy

    def solve(self, task: PublicTask, ctx: TrialContext) -> AgentResult:
        remaining = getattr(ctx, "remaining", None)
        starter_blocks: list[str] = []
        for path in task.output_files:
            try:
                content = ctx.sandbox.read_file(path)
                starter_blocks.append(f"### {path}\n```python\n{content}\n```")
            except AttemptLimitExceeded:
                raise
            except FileNotFoundError:
                starter_blocks.append(f"### {path}\n(missing)")

        prompt = (
            f"{task.prompt}\n\n"
            "Return ONLY a JSON object mapping each output filename to its complete file text.\n"
            f"Allowed output files: {list(task.output_files)}\n\n" + "\n\n".join(starter_blocks)
        )
        if remaining:
            remaining()
        reply = ctx.llm.chat(
            [{"role": "user", "content": prompt}],
            [],
            _DirectCallContext(call_id=f"{task.task_key}:direct-1"),
        )
        raw_content = reply.message.get("content") or ""
        manifest: dict[str, str] = {}
        parsed = _extract_json_object(raw_content) if isinstance(raw_content, str) else {}
        for path in task.output_files:
            value = parsed.get(path)
            if isinstance(value, str):
                if remaining:
                    remaining()
                ctx.sandbox.write_file(path, value)
                manifest[path] = "sha256:" + hashlib.sha256(value.encode("utf-8")).hexdigest()

        return AgentResult(
            final_answer=raw_content if isinstance(raw_content, str) else None,
            stop_reason="final_answer" if self.legacy or manifest else "missing_output",
            iterations=1,
            usage=Usage(
                prompt_tokens=reply.usage.prompt_tokens,
                completion_tokens=reply.usage.completion_tokens,
                model_calls=1,
                upstream_requests=reply.usage.upstream_requests,
                tool_calls=0,
                replay_hits=reply.usage.replay_hits or 0,
                source=reply.usage.source or "provider",
            ),
            output_manifest=manifest,
        )
