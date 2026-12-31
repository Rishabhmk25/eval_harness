"""Unit tests for T2.1 experiment parsing, expansion, scheduling, and cost estimates."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from harness.planner import (
    PlanError,
    PlannedTrial,
    estimate_plan_cost,
    format_plan_summary,
    plan_experiment,
    restore_plan,
)
from harness.tasks import load_task
from harness.types import Limits


def test_smoke_plan_expansion_and_estimates() -> None:
    manifest = plan_experiment(Path("experiments/smoke.yaml"))
    assert manifest.mode == "fixture"
    assert manifest.split == "practice"
    assert len(manifest.tasks) == 2
    assert len(manifest.arms) == 1
    assert len(manifest.trials) == 4
    assert {(t.task_key, t.repeat) for t in manifest.trials} == {
        ("practice/is_palindrome", 0),
        ("practice/is_palindrome", 1),
        ("practice/normalize_tags", 0),
        ("practice/normalize_tags", 1),
    }
    est = manifest.estimate
    assert est.first_attempt_logical_calls == 40
    assert est.retry_logical_calls == 80
    assert est.configured_max_upstream_requests == 0
    assert est.configured_max_total_tokens == 0
    summary = format_plan_summary(manifest)
    assert "40" in summary and "80" in summary


def test_smoke_fixture_replies_cover_both_practice_tasks() -> None:
    replies = json.loads(Path("fixtures/replies/smoke.json").read_text(encoding="utf-8"))
    assert set(replies) == {"practice/is_palindrome", "practice/normalize_tags"}
    for task_key in replies:
        assert len(replies[task_key]["react"]) >= 2


def test_scheduling_is_deterministic_with_two_arms(tmp_path: Path) -> None:
    exp = tmp_path / "two_arm.yaml"
    exp.write_text(
        "schema_version: 1\n"
        "name: two-arm\n"
        "mode: fixture\n"
        "split: practice\n"
        "tasks: [practice/is_palindrome, practice/normalize_tags]\n"
        "arms:\n"
        "  - {id: arm_a, adapter: react, provider: fake, model: m1}\n"
        "  - {id: arm_b, adapter: direct, provider: fake, model: m1}\n"
        "limits: {max_model_calls: 5, max_tokens: 1000, active_timeout_s: 60, "
        "hard_timeout_s: 120, grade_timeout_s: 30}\n"
        "repeats: 2\n"
        "concurrency: 1\n"
        "max_attempts: 1\n"
        "max_transport_attempts: 1\n"
        "max_upstream_requests: 0\n"
        "max_total_tokens: 0\n"
        "schedule_seed: 17\n",
        encoding="utf-8",
    )
    first = plan_experiment(exp)
    second = plan_experiment(exp)
    assert [
        (t.arm_id, t.task_key, t.repeat) for t in first.trials
    ] == [
        (t.arm_id, t.task_key, t.repeat) for t in second.trials
    ]
    assert first.config_hash == second.config_hash
    # Each (task, repeat) block contains both arms interleaved.
    for i in range(0, len(first.trials), 2):
        assert {first.trials[i].arm_id, first.trials[i + 1].arm_id} == {"arm_a", "arm_b"}


def test_rejects_mixed_split_placeholders_and_zero_live_caps(tmp_path: Path) -> None:
    # 1. Mixed split rejected.
    bad_split = tmp_path / "bad_split.yaml"
    bad_split.write_text(
        Path("experiments/smoke.yaml").read_text(encoding="utf-8").replace(
            "split: practice", "split: heldout"
        ),
        encoding="utf-8",
    )
    with pytest.raises(PlanError, match="Split mismatch"):
        plan_experiment(bad_split)

    # 2. Unresolved placeholder rejected.
    bad_ph = tmp_path / "bad_ph.yaml"
    bad_ph.write_text(
        Path("experiments/smoke.yaml").read_text(encoding="utf-8").replace(
            "model: scripted-v1", 'model: "${MY_MODEL}"'
        ),
        encoding="utf-8",
    )
    with pytest.raises(PlanError, match="placeholder"):
        plan_experiment(bad_ph)

    # 3. Live experiment with zero ceilings rejected.
    bad_live = tmp_path / "bad_live.yaml"
    bad_live.write_text(
        Path("experiments/smoke.yaml").read_text(encoding="utf-8").replace(
            "mode: fixture", "mode: live"
        ),
        encoding="utf-8",
    )
    with pytest.raises(PlanError, match="positive max_upstream_requests"):
        plan_experiment(bad_live)


def test_section_6_1_b1_and_b2_cost_examples() -> None:
    # B1: 60 trials, C=10, R=4, A=1, 30,000 tokens each
    b1_limits = Limits(10, 30_000, 300.0, 900.0, 30.0)
    b1_trials = tuple(
        PlannedTrial(i, "a", f"coding/t{i % 10}", "d", i // 10, b1_limits) for i in range(60)
    )
    b1 = estimate_plan_cost(
        b1_trials,
        max_attempts=1,
        max_transport_attempts=4,
        max_upstream_requests=750,
        max_total_tokens=1_800_000,
    )
    assert b1.planned_trials == 60
    assert b1.first_attempt_logical_calls == 600
    assert b1.uncapped_transmissions == 2_400
    assert b1.logical_token_allowance == 1_800_000

    # B2: 90 trials = 30 * (5k + 15k + 30k)
    b2_trials = tuple(
        PlannedTrial(
            i,
            f"b{cap}",
            f"coding/t{i % 10}",
            "d",
            i // 30,
            Limits(10, cap, 300.0, 900.0, 30.0),
        )
        for i, cap in enumerate([5_000] * 30 + [15_000] * 30 + [30_000] * 30)
    )
    b2 = estimate_plan_cost(
        b2_trials,
        max_attempts=1,
        max_transport_attempts=4,
        max_upstream_requests=3_600,
        max_total_tokens=1_500_000,
    )
    assert b2.planned_trials == 90
    assert b2.first_attempt_logical_calls == 900
    assert b2.uncapped_transmissions == 3_600
    assert b2.logical_token_allowance == 1_500_000


def test_normalize_tags_task_loads_cleanly() -> None:
    task = load_task(Path("tasks/practice/normalize_tags"))
    assert task.task_key == "practice/normalize_tags"
    assert task.is_draft is False
    assert task.expected_tests is not None and len(task.expected_tests) == 4


def test_call_budget_experiment_plan_restore_and_validation(tmp_path: Path) -> None:
    manifest = plan_experiment(Path("experiments/call_budget.yaml"))
    assert manifest.mode == "live"
    assert manifest.split == "development"
    assert [a.id for a in manifest.arms] == ["react", "react_budget"]
    assert manifest.metadata["call_budget_notice_arms"] == ["react_budget"]
    assert len(manifest.trials) == 60
    assert manifest.metadata["max_output_tokens"] == 16384
    assert "Call-budget notice arms: react_budget" in format_plan_summary(manifest)

    # Round-trip through restore_plan preserves metadata and config_hash.
    restored = restore_plan({**manifest.to_dict(), "run_id": "test"}, Path("tasks"))
    assert restored.metadata["call_budget_notice_arms"] == ["react_budget"]
    assert restored.config_hash == manifest.config_hash

    # Existing experiments must not gain call_budget_notice_arms metadata.
    b1 = plan_experiment(Path("experiments/b1_16k.yaml"))
    assert "call_budget_notice_arms" not in b1.metadata

    # Reject call_budget_notice on non-ReAct arm.
    bad_adapter = tmp_path / "bad_adapter.yaml"
    bad_adapter.write_text(
        Path("experiments/call_budget.yaml").read_text(encoding="utf-8").replace(
            "  - id: react_budget\n    adapter: react\n    call_budget_notice: true",
            "  - id: react_budget\n    adapter: direct\n    call_budget_notice: true",
        ),
        encoding="utf-8",
    )
    with pytest.raises(PlanError, match="call_budget_notice requires a ReAct arm"):
        plan_experiment(bad_adapter)

    # Reject non-boolean call_budget_notice.
    bad_type = tmp_path / "bad_type.yaml"
    bad_type.write_text(
        Path("experiments/call_budget.yaml").read_text(encoding="utf-8").replace(
            "call_budget_notice: true",
            'call_budget_notice: "yes"',
        ),
        encoding="utf-8",
    )
    with pytest.raises(PlanError, match="call_budget_notice requires a ReAct arm and a boolean"):
        plan_experiment(bad_type)
