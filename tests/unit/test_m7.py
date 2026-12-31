"""Unit tests for M7 budget sweep, loop reminder, manifest diff, and trade-offs."""

from __future__ import annotations

from dataclasses import replace

import pytest

from harness.experiments_m7 import (
    ArmTradeoff,
    LoopReminderController,
    analyze_tradeoffs,
    assert_only_token_cap_changed,
    compare_manifests,
    generate_budget_sweep,
)
from harness.planner import PlannedArm
from harness.types import Limits


def test_budget_sweep_changes_only_token_cap() -> None:
    base = PlannedArm(
        id="react",
        adapter="react",
        provider="cerebras",
        model="qwen-3.8-27b",
        sampling={"temperature": 0},
        limits=Limits(10, 30_000, 300.0, 900.0, 30.0),
    )
    arms = generate_budget_sweep(base, [5_000, 15_000, 30_000])
    assert [a.id for a in arms] == ["react_5000", "react_15000", "react_30000"]
    assert [a.limits.max_tokens for a in arms] == [5_000, 15_000, 30_000]
    for arm in arms:
        assert_only_token_cap_changed(base.limits, arm.limits)

    with pytest.raises(ValueError, match="max_model_calls"):
        assert_only_token_cap_changed(base.limits, replace(base.limits, max_model_calls=12))


def test_loop_reminder_resets_on_edit_and_fires_at_most_once() -> None:
    ctrl = LoopReminderController(enabled=True)
    assert ctrl.observe(tool_name="read", arguments={"p": "a"}, result_digest="r1") is None
    assert ctrl.observe(tool_name="read", arguments={"p": "a"}, result_digest="r1") is None
    # Edit resets the streak.
    assert (
        ctrl.observe(
            tool_name="write", arguments={"p": "a"}, result_digest="w1", workspace_changed=True
        )
        is None
    )
    assert ctrl.observe(tool_name="read", arguments={"p": "a"}, result_digest="r1") is None
    assert ctrl.observe(tool_name="read", arguments={"p": "a"}, result_digest="r1") is None
    reminder = ctrl.observe(tool_name="read", arguments={"p": "a"}, result_digest="r1")
    assert reminder is not None and "Change strategy" in reminder
    # Never fires a second time.
    assert ctrl.observe(tool_name="read", arguments={"p": "a"}, result_digest="r1") is None
    assert ctrl.trigger_count == 1


def test_manifest_diff_and_tradeoff_dominance() -> None:
    diffs = compare_manifests(
        {"run_id": "a", "model": "m1", "max_tokens": 5000},
        {"run_id": "b", "model": "m1", "max_tokens": 15000},
    )
    assert diffs == {"max_tokens": (5000, 15000)}

    ranked = analyze_tradeoffs(
        [
            ArmTradeoff("fast_good", pass_rate=0.8, mean_tokens=5000, mean_active_s=2.0),
            ArmTradeoff("slow_worse", pass_rate=0.6, mean_tokens=8000, mean_active_s=5.0),
        ]
    )
    by_id = {r.arm_id: r for r in ranked}
    assert by_id["fast_good"].dominated is False
    assert by_id["slow_worse"].dominated is True
    assert by_id["slow_worse"].dominated_by == ("fast_good",)


def test_dashboard_bundle_loads_without_duckdb() -> None:
    from pathlib import Path

    from harness.dashboard.app import build_overview, load_bundle

    bundle = load_bundle(Path("fixtures/demo/bundle.json"))
    overview = build_overview(bundle)
    assert overview["synthetic"] is True
    assert overview["example_count"] == 5
    outcomes = {ex["outcome"] for ex in bundle["examples"]}
    assert outcomes == {"passed", "wrong_answer", "limit_exceeded"}
