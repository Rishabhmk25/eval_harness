"""Observable trace metrics and outcome diagnostics (T6.1–T6.2)."""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from typing import Any


def _canon_args(args: Any) -> str:
    return hashlib.sha256(
        json.dumps(args, sort_keys=True, separators=(",", ":"), default=str).encode("utf-8")
    ).hexdigest()


@dataclass(frozen=True)
class ToolAction:
    """Normalized observable tool action from a trace."""

    seq: int
    name: str
    arguments: Any
    ok: bool
    elapsed_s: float = 0.0
    is_invalid: bool = False
    is_command: bool = False
    command_exit_code: int | None = None
    is_edit: bool = False
    workspace_changed: bool = False
    result_digest: str = ""
    tokens_before_or_at: int | None = None


@dataclass(frozen=True)
class TraceMetrics:
    invalid_tool_rate: float | str
    invalid_tool_count: int
    total_tool_calls: int
    command_failure_rate: float | str
    command_failure_count: int
    completed_commands: int
    repetition_flagged: bool
    repetition_seqs: tuple[int, ...]
    recovery_rate: float | str
    recovered_count: int
    failed_tool_calls: int
    time_to_first_edit_s: float | str
    tokens_before_first_edit: int | str
    tokens_after_first_edit: int | str
    tokens_no_edit: int | str
    complete_trace: bool


def compute_trace_metrics(
    actions: list[ToolAction],
    *,
    model_token_steps: list[tuple[float, int | None]] | None = None,
    complete_trace: bool = True,
    has_tool_stream: bool = True,
) -> TraceMetrics:
    """Compute section M6 trace metrics, using ``'unavailable'`` for zero denominators."""
    if not has_tool_stream:
        return TraceMetrics(
            invalid_tool_rate="unavailable",
            invalid_tool_count=0,
            total_tool_calls=0,
            command_failure_rate="unavailable",
            command_failure_count=0,
            completed_commands=0,
            repetition_flagged=False,
            repetition_seqs=(),
            recovery_rate="unavailable",
            recovered_count=0,
            failed_tool_calls=0,
            time_to_first_edit_s="unavailable",
            tokens_before_first_edit="unavailable",
            tokens_after_first_edit="unavailable",
            tokens_no_edit="unavailable",
            complete_trace=complete_trace,
        )

    total_calls = len(actions)
    invalid_calls = sum(1 for a in actions if a.is_invalid)
    invalid_rate: float | str = (invalid_calls / total_calls) if total_calls > 0 else "unavailable"

    completed_cmds = [a for a in actions if a.is_command and a.command_exit_code is not None]
    cmd_failures = sum(1 for a in completed_cmds if a.command_exit_code != 0)
    cmd_rate: float | str = (
        (cmd_failures / len(completed_cmds)) if completed_cmds else "unavailable"
    )

    # Repetition flag: same tool + canonical args 3x consecutively with no edit/new result.
    rep_seqs: list[int] = []
    streak: list[ToolAction] = []
    prev_key: tuple[str, str, str] | None = None
    for act in actions:
        key = (act.name, _canon_args(act.arguments), act.result_digest)
        if act.workspace_changed or act.is_edit:
            streak = []
            prev_key = None
            continue
        if prev_key == key:
            streak.append(act)
        else:
            streak = [act]
            prev_key = key
        if len(streak) == 3:
            rep_seqs.append(act.seq)

    # Recovery rate: failed tool call followed by success of same tool within next 3 calls.
    failed_indices = [i for i, a in enumerate(actions) if not a.ok]
    recovered = 0
    for idx in failed_indices:
        tool_name = actions[idx].name
        window = actions[idx + 1 : idx + 4]
        if any(w.name == tool_name and w.ok for w in window):
            recovered += 1
    recovery_rate: float | str = (
        (recovered / len(failed_indices))
        if (complete_trace and failed_indices)
        else "unavailable"
    )

    first_edit = next((a for a in actions if a.is_edit), None)
    ttfe: float | str = first_edit.elapsed_s if first_edit is not None else "no_edit"

    steps = model_token_steps or []
    if not steps or any(tok is None for _, tok in steps):
        tok_before: int | str = "unavailable"
        tok_after: int | str = "unavailable"
        tok_no_edit: int | str = "unavailable"
    elif first_edit is None:
        tok_before = 0
        tok_after = 0
        tok_no_edit = sum(tok for _, tok in steps if tok is not None)
    else:
        tok_before = sum(tok for t, tok in steps if tok is not None and t <= first_edit.elapsed_s)
        tok_after = sum(tok for t, tok in steps if tok is not None and t > first_edit.elapsed_s)
        tok_no_edit = 0

    return TraceMetrics(
        invalid_tool_rate=invalid_rate,
        invalid_tool_count=invalid_calls,
        total_tool_calls=total_calls,
        command_failure_rate=cmd_rate,
        command_failure_count=cmd_failures,
        completed_commands=len(completed_cmds),
        repetition_flagged=bool(rep_seqs),
        repetition_seqs=tuple(rep_seqs),
        recovery_rate=recovery_rate,
        recovered_count=recovered,
        failed_tool_calls=len(failed_indices),
        time_to_first_edit_s=ttfe,
        tokens_before_first_edit=tok_before,
        tokens_after_first_edit=tok_after,
        tokens_no_edit=tok_no_edit,
        complete_trace=complete_trace,
    )


@dataclass(frozen=True)
class DiagnosticReport:
    """Separates measured trial outcomes from heuristic diagnostic flags."""

    measured_outcome: str | None
    flags: tuple[str, ...]
    telemetry_status: str  # "complete" | "incomplete" | "unavailable"


def diagnose_trial(
    *,
    measured_outcome: str | None,
    metrics: TraceMetrics,
    has_tool_stream: bool = True,
) -> DiagnosticReport:
    """Attach zero or more heuristic flags without overriding the measured outcome."""
    if not has_tool_stream:
        return DiagnosticReport(measured_outcome, ("telemetry_unavailable",), "unavailable")

    flags: list[str] = []
    if not metrics.complete_trace:
        flags.append("incomplete_trace")
    if metrics.repetition_flagged:
        flags.append("repetition_loop")
    if metrics.failed_tool_calls > 0 and metrics.recovered_count > 0:
        flags.append("recovered_tool_error")
    if isinstance(metrics.invalid_tool_rate, float) and metrics.invalid_tool_rate > 0:
        flags.append("invalid_tool_usage")
    if isinstance(metrics.command_failure_rate, float) and metrics.command_failure_rate > 0:
        flags.append("command_failure_observed")
    status = "complete" if metrics.complete_trace else "incomplete"
    return DiagnosticReport(measured_outcome, tuple(flags), status)
