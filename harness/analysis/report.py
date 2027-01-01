"""Efficiency metrics and Markdown/JSON report rendering from saved artifacts (T2.5.5–T2.5.6)."""

from __future__ import annotations

import json
from collections import defaultdict
from dataclasses import asdict, dataclass
from pathlib import Path
from statistics import fmean
from typing import Any

from harness.analysis.diff import Comparison, compare
from harness.analysis.statistics import ArmResults, ArmSummary, load_arm, summarize
from harness.analysis.traces import ToolAction, compute_trace_metrics, diagnose_trial
from harness.artifacts import _publish
from harness.budgets import AdmissionJournal
from harness.events import read_trace
from harness.experiments_m7 import ArmTradeoff, analyze_tradeoffs
from harness.types import RunPolicy


def _percentile(values: list[float], fraction: float) -> float | None:
    if not values:
        return None
    ordered = sorted(values)
    loc = (len(ordered) - 1) * fraction
    low = int(loc)
    high = min(low + 1, len(ordered) - 1)
    return ordered[low] + (ordered[high] - ordered[low]) * (loc - low)


@dataclass(frozen=True)
class LatencySummary:
    sample_count: int
    median_s: float | None
    p95_s: float | None


@dataclass(frozen=True)
class EfficiencySummary:
    active_time: LatencySummary
    wall_time: LatencySummary
    prompt_tokens: int | None
    completion_tokens: int | None
    total_tokens: int | None
    usage_coverage: float | None
    tokens_per_success: float | None
    upstream_requests: int | None
    unresolved_holds: int
    revision_warnings: tuple[str, ...]


def summarize_efficiency(
    arm: ArmResults,
    summary: ArmSummary,
    *,
    unresolved_holds: int = 0,
    revision_warnings: tuple[str, ...] | None = None,
) -> EfficiencySummary:
    """Compute latency, token consumption, usage coverage, and explicit missing-data flags."""
    active_samples: list[float] = []
    wall_samples: list[float] = []
    total_prompt = 0
    total_completion = 0
    total_upstream = 0
    usage_present = 0
    usage_missing = 0
    upstream_missing = False
    passes = summary.outcomes.get("passed", 0)
    warnings = list(revision_warnings or ())

    for trial in arm.trials:
        selected = trial.selected
        if selected is None:
            continue
        active_s = selected.durations.get("active_s")
        if active_s is not None:
            active_samples.append(float(active_s))
        wall_s = selected.durations.get("wall_s")
        if wall_s is not None:
            wall_samples.append(float(wall_s))

        if selected.result is not None:
            usage = selected.result.usage
            if usage.prompt_tokens is not None and usage.completion_tokens is not None:
                total_prompt += usage.prompt_tokens
                total_completion += usage.completion_tokens
                usage_present += 1
            else:
                usage_missing += 1
            if usage.upstream_requests is not None:
                total_upstream += usage.upstream_requests
            else:
                upstream_missing = True
        else:
            usage_missing += 1
            upstream_missing = True

    if not warnings and revision_warnings is None:
        warnings.append("model revision metadata unavailable (unverified)")

    total_usage_trials = usage_present + usage_missing
    usage_coverage = (usage_present / total_usage_trials) if total_usage_trials else None
    complete_usage = usage_present > 0 and usage_missing == 0
    prompt_out = total_prompt if complete_usage else None
    completion_out = total_completion if complete_usage else None
    total_out = (total_prompt + total_completion) if complete_usage else None
    tokens_per_success = (total_out / passes) if (total_out is not None and passes > 0) else None
    upstream_out = total_upstream if (not upstream_missing and total_usage_trials > 0) else None

    return EfficiencySummary(
        active_time=LatencySummary(
            sample_count=len(active_samples),
            median_s=_percentile(active_samples, 0.5),
            p95_s=_percentile(active_samples, 0.95),
        ),
        wall_time=LatencySummary(
            sample_count=len(wall_samples),
            median_s=_percentile(wall_samples, 0.5),
            p95_s=_percentile(wall_samples, 0.95),
        ),
        prompt_tokens=prompt_out,
        completion_tokens=completion_out,
        total_tokens=total_out,
        usage_coverage=usage_coverage,
        tokens_per_success=tokens_per_success,
        upstream_requests=upstream_out,
        unresolved_holds=unresolved_holds,
        revision_warnings=tuple(warnings),
    )


def _ledger(run_dir: Path, manifest: dict[str, Any]) -> dict[str, Any] | None:
    if manifest["mode"] != "live":
        return None
    journal = AdmissionJournal(run_dir, RunPolicy(**manifest["policy"]), resume=True)
    return {
        "settled_requests": len(journal.settled),
        "settled_tokens": sum(journal.settled.values()),
        "unresolved_holds": len(journal.holds),
        "held_tokens": sum(journal.holds.values()),
        "cancelled_before_send": len(journal.cancelled),
        "identity_mismatch": journal.identity_mismatch,
    }


def _provider_warnings(run_dir: Path) -> tuple[str, ...]:
    values: dict[str, dict[str, set[str]]] = {
        "revision": defaultdict(set),
        "fingerprint": defaultdict(set),
    }
    missing = 0
    for path in sorted(run_dir.glob("trials/**/responses/*.json")):
        reply = json.loads(path.read_text())["reply"]
        evidence = reply.get("evidence") or {}
        if not evidence.get("revision"):
            missing += 1
        for field, groups in values.items():
            if evidence.get(field):
                groups[evidence[field]].add(str(path.parent.parent.relative_to(run_dir / "trials")))
    warnings = []
    if missing or not values["revision"]:
        warnings.append(f"model revision unverified ({missing} responses without revision)")
    for field, groups in values.items():
        if len(groups) > 1:
            affected = sorted({name for group in groups.values() for name in group})
            warnings.append(f"Multiple provider {field} values across {', '.join(affected)}")
    return tuple(warnings)


def _observations(run_dir: Path, arm: ArmResults, detailed: bool) -> list[dict[str, Any]]:
    rows = []
    for trial in arm.trials:
        for n, record in enumerate(trial.attempts, 1):
            folder = (
                run_dir
                / "trials"
                / arm.arm_id
                / trial.task_key
                / str(trial.repeat)
                / f"attempt-{n}"
            )
            log = read_trace(folder / "events.jsonl")
            start = (record.durations.get("solve_start_s") if record else None) or 0
            actions = []
            steps = []
            reminders = []
            for event in log.events:
                elapsed = max(0.0, event.elapsed_ms / 1000 - start)
                if event.kind == "model_response":
                    steps.append((elapsed, event.tokens))
                if event.kind == "loop_reminder":
                    reminders.append(event.seq)
                if event.kind != "tool_result":
                    continue
                name = event.summary.rsplit(" (", 1)[0]
                actions.append(
                    ToolAction(
                        event.seq,
                        name,
                        event.argument_hash,
                        event.summary.endswith("(ok)") and event.exit_code in (None, 0),
                        elapsed,
                        bool(event.invalid),
                        name == "run_command",
                        event.exit_code,
                        bool(event.edited),
                        bool(event.edited),
                        event.payload_ref or "",
                    )
                )
            available = detailed and all(a.arguments for a in actions)
            complete = bool(
                record
                and record.result
                and not log.issues
                and len(actions) == record.result.usage.tool_calls
            )
            metrics = compute_trace_metrics(
                actions, model_token_steps=steps, complete_trace=complete, has_tool_stream=available
            )
            diagnostic = diagnose_trial(
                measured_outcome=record.outcome if record else None,
                metrics=metrics,
                has_tool_stream=available,
            )
            rows.append(
                {
                    "task": trial.task_key,
                    "repeat": trial.repeat,
                    "attempt": n,
                    "selected": record is not None and record is trial.selected,
                    "reason": record.reason_code if record else "interrupted",
                    "reminder_events": reminders,
                    "edit_events": [a.seq for a in actions if a.is_edit],
                    "metrics": asdict(metrics) if available else None,
                    **asdict(diagnostic),
                }
            )
    return rows


def _arm_entry_dict(summary: ArmSummary, efficiency: EfficiencySummary) -> dict[str, Any]:
    return {
        "arm_id": summary.arm_id,
        "planned": summary.planned,
        "valid": summary.valid,
        "unresolved": summary.unresolved,
        "pending": summary.pending,
        "outcomes": dict(summary.outcomes),
        "attempt_outcomes": dict(summary.attempt_outcomes),
        "task_rates": dict(summary.task_rates),
        "missing_tasks": list(summary.missing_tasks),
        "represented_tasks": summary.represented_tasks,
        "planned_tasks": summary.planned_tasks,
        "score": asdict(summary.score),
        "efficiency": asdict(efficiency),
    }


def _comparison_dict(comp: Comparison) -> dict[str, Any]:
    return {
        "planned_pairs": comp.planned_pairs,
        "valid_pairs": comp.valid_pairs,
        "planned_tasks": comp.planned_tasks,
        "matched_tasks": comp.matched_tasks,
        "pair_coverage": comp.pair_coverage,
        "task_coverage": comp.task_coverage,
        "provisional": comp.provisional,
        "dropped": {f"{k[0]}#{k[1]}": v for k, v in comp.dropped.items()},
        "task_differences_pp": dict(comp.task_differences_pp),
        "difference_pp": asdict(comp.difference_pp),
    }


def build_report(run_dir: Path) -> dict[str, Any]:
    """Build one canonical report dictionary from saved run artifacts."""
    manifest = json.loads((run_dir / "manifest.json").read_text(encoding="utf-8"))
    ledger = _ledger(run_dir, manifest)
    unresolved_holds = ledger["unresolved_holds"] if ledger else 0
    revisions = _provider_warnings(run_dir) if ledger else ()
    tradeoffs = []
    arm_ids = [str(arm["id"]) for arm in manifest["arms"]]
    arm_results: list[ArmResults] = []
    arm_entries: list[dict[str, Any]] = []
    for arm_id in arm_ids:
        loaded = load_arm(run_dir, arm_id)
        summary = summarize(loaded)
        efficiency = summarize_efficiency(
            loaded, summary, unresolved_holds=unresolved_holds, revision_warnings=revisions
        )
        adapter = next(a["adapter"] for a in manifest["arms"] if a["id"] == arm_id)
        entry = _arm_entry_dict(summary, efficiency)
        entry["attempts"] = _observations(
            run_dir,
            loaded,
            adapter == "react" and manifest["metadata"].get("trace_version", 1) >= 2,
        )
        times = [h.selected.durations.get("active_s") for h in loaded.trials if h.selected]
        if (
            summary.score.mean is not None
            and efficiency.total_tokens is not None
            and times
            and all(t is not None for t in times)
        ):
            tradeoffs.append(
                ArmTradeoff(
                    arm_id,
                    summary.score.mean,
                    efficiency.total_tokens / summary.valid,
                    fmean(t for t in times if t is not None),
                    interval=summary.score.interval,
                )
            )
        arm_results.append(loaded)
        arm_entries.append(entry)

    comparison_data: dict[str, Any] | None = None
    if len(arm_results) == 2:
        comparison_data = _comparison_dict(compare(arm_results[0], arm_results[1]))

    return {
        "run_id": manifest.get("run_id", run_dir.name),
        "name": manifest.get("name", ""),
        "mode": manifest.get("mode", ""),
        "split": manifest.get("split", ""),
        "config_hash": manifest.get("config_hash", ""),
        "unresolved_holds": unresolved_holds,
        "arms": arm_entries,
        "all_attempt_charges": ledger,
        "tradeoffs": [a.to_dict() for a in analyze_tradeoffs(tradeoffs)],
        "comparison": comparison_data,
    }


def _fmt_pct(value: float | None) -> str:
    return f"{value * 100.0:.1f}%" if value is not None else "unavailable"


def _fmt_num(value: float | int | None, suffix: str = "") -> str:
    if value is None:
        return "unavailable"
    if isinstance(value, float):
        return f"{value:.2f}{suffix}"
    return f"{value}{suffix}"


def render_json(report: dict[str, Any]) -> str:
    """Render deterministic JSON from a report dictionary."""
    return json.dumps(report, sort_keys=True, indent=2, allow_nan=False) + "\n"


def render_markdown(report: dict[str, Any]) -> str:
    """Render Markdown from the exact same report dictionary as ``render_json``."""
    lines = [
        f"# Run Report: {report['name'] or report['run_id']}",
        "",
        f"- **Run ID**: `{report['run_id']}`",
        f"- **Mode / Split**: `{report['mode']}` / `{report['split']}`",
        f"- **Config hash**: `{report['config_hash']}`",
        f"- **Unresolved charge holds**: {report['unresolved_holds']}",
        "",
        "| Arm | Valid / planned | Tasks represented | Pass rate | "
        "Tokens / success | Median active time | Unresolved |",
        "|---|---:|---:|---:|---:|---:|---:|",
    ]
    warnings: list[str] = []
    for arm in report["arms"]:
        eff = arm["efficiency"]
        score = arm["score"]
        interval = score.get("interval")
        rate_str = _fmt_pct(score.get("mean"))
        if interval is not None:
            rate_str += f" ({interval[0] * 100.0:.1f}%–{interval[1] * 100.0:.1f}%)"
        lines.append(
            f"| {arm['arm_id']} | {arm['valid']} / {arm['planned']} | "
            f"{arm['represented_tasks']} / {arm['planned_tasks']} | {rate_str} | "
            f"{_fmt_num(eff['tokens_per_success'])} | "
            f"{_fmt_num(eff['active_time']['median_s'], 's')} | {arm['unresolved']} |"
        )
        for w in eff.get("revision_warnings", ()):
            warnings.append(f"{arm['arm_id']}: {w}")
        if eff["usage_coverage"] is not None and eff["usage_coverage"] < 1.0:
            warnings.append(
                f"{arm['arm_id']}: incomplete usage coverage ({eff['usage_coverage'] * 100.0:.1f}%)"
            )

    if ledger := report.get("all_attempt_charges"):
        lines.extend(
            [
                "",
                "## Provider usage across all attempts",
                "",
                f"{ledger['settled_requests']} requests used {ledger['settled_tokens']} tokens. "
                f"Open reservations cover {ledger['held_tokens']} more tokens.",
                "The efficiency table uses selected trials only.",
            ]
        )
        if ledger.get("identity_mismatch"):
            warnings.append(f"Paused for model mismatch at {ledger['identity_mismatch']}")
    if report.get("tradeoffs"):
        lines.extend(["", "## Descriptive trade-offs", ""])
        for point in report["tradeoffs"]:
            status = ", ".join(point["dominated_by"]) or "none"
            lines.append(
                f"- {point['arm_id']} averaged {point['mean_tokens']:.1f} tokens and "
                f"{point['mean_active_s']:.2f}s. Dominating arms = {status}."
            )
    for arm in report["arms"]:
        attempts = arm.get("attempts", [])
        if attempts:
            counts = sum(len(a["reminder_events"]) for a in attempts)
            loops = sum("repetition_loop" in a["flags"] for a in attempts)
            observed = sum(a["telemetry_status"] == "complete" for a in attempts)
            loop_summary = f"{loops} observed loops" if observed else "loop count unavailable"
            lines.extend(
                [
                    "",
                    f"**{arm['arm_id']}** has {observed}/{len(attempts)} complete "
                    f"tool traces, {loop_summary} and {counts} logged reminders.",
                ]
            )
    comp = report.get("comparison")
    if comp is not None:
        diff = comp["difference_pp"]
        lines.extend(
            [
                "",
                "## Paired comparison (B − A)",
                "",
                f"- **Difference**: {_fmt_num(diff.get('mean'), ' pp')}",
                f"- **Valid pairs**: {comp['valid_pairs']} / {comp['planned_pairs']} "
                f"({_fmt_pct(comp['pair_coverage'])})",
                f"- **Matched tasks**: {comp['matched_tasks']} / {comp['planned_tasks']} "
                f"({_fmt_pct(comp['task_coverage'])})",
                f"- **Provisional**: {comp['provisional']}",
            ]
        )

        if interval := diff.get("interval"):
            lines.append(f"- 95% task bootstrap interval {interval[0]:.2f} to {interval[1]:.2f} pp")

    if warnings:
        lines.extend(["", "## Warnings", ""])
        for warning in warnings:
            lines.append(f"- {warning}")

    return "\n".join(lines) + "\n"


def write_report(run_dir: Path) -> tuple[Path, Path]:
    """Rebuild and atomically write ``summary.json`` and ``report.md``."""
    report = build_report(run_dir)
    json_path = run_dir / "summary.json"
    md_path = run_dir / "report.md"
    _publish(json_path, render_json(report))
    _publish(md_path, render_markdown(report))
    return json_path, md_path
