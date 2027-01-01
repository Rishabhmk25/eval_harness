"""Attempt-local ordered model recordings and strict offline playback."""

from __future__ import annotations

import hashlib
import json
import math
from collections.abc import Callable
from dataclasses import asdict, replace
from pathlib import Path
from typing import Any

from harness.artifacts import AttemptWriter, ReplayError, _publish
from harness.planner import PlannedArm
from harness.ratelimit import RateLimiter, call_with_replay_bypass
from harness.runner import AttemptIdentity
from harness.scorers.coding import _read_regular_tree
from harness.types import (
    LLM,
    Attempt,
    CallContext,
    CallEvidence,
    Event,
    Grade,
    Reply,
    Submission,
    Usage,
)


def digest(data: object) -> str:
    encoded = json.dumps(data, sort_keys=True, separators=(",", ":"), allow_nan=False)
    return hashlib.sha256(encoded.encode()).hexdigest()


def request_digest(
    arm: PlannedArm,
    messages: list[dict[str, Any]],
    tools: list[dict[str, Any]],
    max_output_tokens: int | None = None,
) -> str:
    return digest(
        {
            "protocol": 1,
            "provider": arm.provider,
            "model": arm.model,
            "messages": messages,
            "tools": tools,
            "parameters": arm.sampling,
            "max_output_tokens": max_output_tokens,
        }
    )


def decode_reply(data: dict[str, Any]) -> Reply:
    msg = data["message"]
    usage = data["usage"]
    if not isinstance(msg, dict) or msg.get("role") != "assistant":
        raise ValueError("Invalid assistant message")
    calls = msg.get("tool_calls", [])
    if calls is None:
        calls = []
    if not isinstance(calls, list) or ("content" not in msg and not calls):
        raise ValueError("Missing assistant content or tool calls")
    if msg.get("content") is not None and not isinstance(msg["content"], str):
        raise ValueError("Invalid content")
    for call in calls:
        if not isinstance(call, dict) or not isinstance(call.get("id"), str):
            raise ValueError("Invalid tool call")
        fn = call["function"]
        if (
            not isinstance(fn, dict)
            or not isinstance(fn["name"], str)
            or not isinstance(fn["arguments"], (str, dict))
        ):
            raise ValueError("Invalid function")
    counts = Usage(**usage)
    if counts.source is not None and not isinstance(counts.source, str):
        raise ValueError("Invalid usage source")
    for key, value in asdict(counts).items():
        if value is not None and key != "source" and (type(value) is not int or value < 0):
            raise ValueError("Invalid usage")
    evidence = data.get("evidence")
    return Reply(msg, counts, CallEvidence(**evidence) if evidence is not None else None)


class RecordingLLM:
    def __init__(
        self,
        inner: LLM,
        writer: AttemptWriter,
        arm: PlannedArm,
        max_output_tokens: int | None = None,
    ) -> None:
        self.inner = inner
        self.writer = writer
        self.arm = arm
        self.max_output_tokens = max_output_tokens
        self.index = 0

    def set_deadline(self, deadline: float, reason: str) -> None:
        setter = getattr(self.inner, "set_deadline", None)
        if setter:
            setter(deadline, reason)

    def chat(
        self, messages: list[dict[str, Any]], tools: list[dict[str, Any]], ctx: CallContext
    ) -> Reply:
        self.index += 1
        if ctx.request_seq != self.index:
            raise ValueError("Out-of-order request")
        key = self.writer.identity.attempt_key
        request = {
            "attempt_key": key,
            "index": self.index,
            "digest": request_digest(self.arm, messages, tools, self.max_output_tokens),
        }
        name = f"{self.index}.json"
        _publish(self.writer.path / "requests" / name, json.dumps(request))
        try:
            reply = self.inner.chat(messages, tools, ctx)
        except Exception as exc:
            self.writer.event(
                Event(
                    key, 0, 0, "model_error", "llm", call_id=ctx.call_id, summary=type(exc).__name__
                )
            )
            raise
        data = asdict(reply)
        envelope = {**request, "response_version": 2, "reply": data, "reply_digest": digest(data)}
        _publish(self.writer.path / "responses" / name, json.dumps(envelope, allow_nan=False))
        return reply


def no_upstream() -> object:
    raise AssertionError("Replay must never dispatch")


class ReplayLLM:
    def __init__(
        self,
        source: AttemptIdentity,
        path: Path,
        writer: AttemptWriter,
        arm: PlannedArm,
        *,
        max_output_tokens: int | None = None,
        limiter: RateLimiter | None = None,
        dispatch: Callable[[], object] = no_upstream,
    ):
        self.source = source
        self.path = path
        self.writer = writer
        self.arm = arm
        self.index = 0
        self.max_output_tokens = max_output_tokens
        self.limiter = limiter or RateLimiter(rpm=1)
        self.dispatch = dispatch

    def chat(
        self, messages: list[dict[str, Any]], tools: list[dict[str, Any]], ctx: CallContext
    ) -> Reply:
        self.index += 1
        seq = self.writer.seq
        if ctx.request_seq != self.index:
            raise ReplayError(seq, "out-of-order request")
        expected = request_digest(self.arm, messages, tools, self.max_output_tokens)
        for folder in ("requests", "responses"):
            path = self.path / folder / f"{self.index}.json"
            try:
                item = json.loads(path.read_text())
                if item["attempt_key"] != self.source.attempt_key:
                    raise ReplayError(seq, "wrong source attempt or repeat")
                if type(item["index"]) is not int or item["index"] != self.index:
                    raise ReplayError(seq, "wrong sequence index")
                if item["digest"] != expected:
                    raise ReplayError(seq, "request digest mismatch")
                if folder == "responses":
                    if item.get("response_version", 1) not in (1, 2):
                        raise ValueError("Unsupported response version")
                    if item["reply_digest"] != digest(item["reply"]):
                        raise ValueError("reply digest mismatch")
                    reply = decode_reply(item["reply"])
            except FileNotFoundError as exc:
                raise ReplayError(seq, f"missing {folder} entry {self.index}") from exc
            except (TypeError, ValueError, KeyError) as exc:
                raise ReplayError(seq, f"malformed {folder} entry {self.index}") from exc
        hit, _ = call_with_replay_bypass(
            replay_hit=reply, limiter=self.limiter, dispatch=self.dispatch
        )
        assert isinstance(hit, Reply)
        return replace(
            hit, usage=replace(hit.usage, upstream_requests=0, replay_hits=1, source="replay")
        )


class ReplayWriter(AttemptWriter):
    """Advance only at recorded boundaries, validating each event before continuing."""

    def __init__(
        self,
        root: Path,
        identity: AttemptIdentity,
        source: AttemptIdentity,
        path: Path,
        record: Attempt,
    ) -> None:
        super().__init__(root, identity, 0.0)
        self.source = source
        self.source_path = path
        self.record = record
        self.events = (path / "events.jsonl").read_text().splitlines()
        self.now = self.solve_start = 0.0
        self.clock = lambda: self.now

    def event(self, event: Event) -> None:
        seq = self.seq + 1
        try:
            original = Event(**json.loads(self.events[self.seq]))
            elapsed = original.elapsed_ms / 1000
            if not math.isfinite(elapsed) or elapsed < self.now - 1e-6:
                raise ValueError("Non-monotonic event")
        except (ValueError, TypeError, IndexError) as exc:
            raise ReplayError(seq, "missing or malformed event") from exc
        call = event.call_id
        if call and event.kind.startswith("model_"):
            call = call.replace(self.identity.attempt_key + ":", self.source.attempt_key + ":", 1)
        expected = replace(
            event,
            attempt_key=self.source.attempt_key,
            seq=seq,
            elapsed_ms=original.elapsed_ms,
            call_id=call,
        )
        observed = self.redactor.event(expected)
        if observed != original:
            if (
                original.kind == observed.kind == "tool_result"
                and original.payload_ref != observed.payload_ref
            ):
                raise ReplayError(seq, "tool_result digest mismatch")
            raise ReplayError(seq, f"{original.kind} mismatch (observed {event.kind})")
        self.now = elapsed
        if event.kind == "solve":
            self.solve_start = elapsed
        super().event(event)
        if event.kind == "solve":
            self.now = self.record.durations.get("solve_start_s") or elapsed

    def solver_finished(self) -> None:
        active = self.record.durations.get("active_s")
        if active is not None:
            self.now = self.record.durations.get("solve_end_s") or self.solve_start + active

    def outputs(self, submission: Submission) -> None:
        super().outputs(submission)

        def hashes(path: Path) -> dict[str, str]:
            return {
                name: hashlib.sha256(data).hexdigest()
                for name, data in _read_regular_tree(path / "outputs").items()
            }

        if hashes(self.source_path) != hashes(self.path):
            raise ReplayError(self.seq, "output digest mismatch")

    def finish(self, record: Attempt, grade: Grade | None) -> None:
        for field in ("outcome", "reason_code", "correctness", "within_budget"):
            if getattr(record, field) != getattr(self.record, field):
                raise ReplayError(self.seq + 1, f"{field} mismatch")
        original, result = self.record.result, record.result
        if result and original:
            simulated = replace(
                original.usage,
                upstream_requests=0,
                replay_hits=original.usage.model_calls,
                source="replay",
            )
            if replace(original, usage=simulated) != result:
                raise ReplayError(self.seq + 1, "simulated usage or result mismatch")
        elif original != result:
            raise ReplayError(self.seq + 1, "missing result")
        if self.seq + 1 != len(self.events):
            raise ReplayError(self.seq + 1, "unexpected trace length")
        super().finish(record, grade)
