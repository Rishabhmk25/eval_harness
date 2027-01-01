"""Unit tests for T2.5.5 efficiency metrics and T2.5.6 Markdown/JSON rendering."""

from __future__ import annotations

import json
from pathlib import Path

from harness.analysis.report import (
    build_report,
    render_json,
    render_markdown,
    summarize_efficiency,
)
from harness.analysis.statistics import ArmResults, summarize
from harness.recovery import History
from harness.types import AgentResult, Attempt, Usage


def _attempt(
    *,
    outcome: str,
    active_s: float,
    wall_s: float,
    prompt_tokens: int | None,
    completion_tokens: int | None,
    upstream_requests: int | None = 1,
    revision: str | None = None,
) -> Attempt:
    evidence = {"model_revision": revision} if revision else {}
    return Attempt(
        identity={"run_id": "r", "arm_id": "a", "task_key": "coding/t", "repeat": 0},
        outcome=outcome,  # type: ignore[arg-type]
        reason_code=outcome,
        correctness=(outcome == "passed"),
        within_budget=True,
        durations={"active_s": active_s, "wall_s": wall_s},
        result=AgentResult(
            final_answer="ok",
            stop_reason="final_answer",
            iterations=1,
            usage=Usage(
                prompt_tokens=prompt_tokens,
                completion_tokens=completion_tokens,
                model_calls=1,
                upstream_requests=upstream_requests,
            ),
            output_manifest={},
        ),
        scorer_evidence=evidence,
    )


def test_efficiency_explicitly_reports_missing_usage_metadata_and_zero_successes() -> None:
    trials = (
        History(
            "a",
            "coding/t1",
            "d1",
            0,
            (
                _attempt(
                    outcome="wrong_answer",
                    active_s=2.0,
                    wall_s=3.0,
                    prompt_tokens=None,
                    completion_tokens=None,
                ),
            ),
        ),
        History(
            "a",
            "coding/t2",
            "d2",
            0,
            (
                _attempt(
                    outcome="wrong_answer",
                    active_s=4.0,
                    wall_s=5.0,
                    prompt_tokens=100,
                    completion_tokens=20,
                ),
            ),
        ),
    )
    arm = ArmResults("a", "development", "g1", trials, bootstrap_samples=100, seed=42)
    summary = summarize(arm)
    eff = summarize_efficiency(arm, summary, unresolved_holds=2)
    assert eff.usage_coverage == 0.5
    assert eff.total_tokens is None
    assert eff.tokens_per_success is None
    assert eff.unresolved_holds == 2
    assert eff.active_time.sample_count == 2
    assert eff.active_time.median_s == 3.0
    assert any("unverified" in w for w in eff.revision_warnings)


def test_markdown_and_json_render_from_same_summary(tmp_path: Path) -> None:
    report = {
        "run_id": "run-1",
        "name": "smoke",
        "mode": "fixture",
        "split": "practice",
        "config_hash": "abc",
        "unresolved_holds": 1,
        "arms": [
            {
                "arm_id": "react",
                "planned": 2,
                "valid": 2,
                "unresolved": 0,
                "pending": 0,
                "outcomes": {"passed": 1, "wrong_answer": 1},
                "attempt_outcomes": {},
                "task_rates": {"practice/is_palindrome": 1.0},
                "missing_tasks": [],
                "represented_tasks": 2,
                "planned_tasks": 2,
                "score": {"mean": 0.5, "interval": [0.0, 1.0], "warnings": []},
                "efficiency": {
                    "active_time": {"sample_count": 2, "median_s": 3.5, "p95_s": 4.9},
                    "wall_time": {"sample_count": 2, "median_s": 4.0, "p95_s": 5.5},
                    "prompt_tokens": 200,
                    "completion_tokens": 50,
                    "total_tokens": 250,
                    "usage_coverage": 1.0,
                    "tokens_per_success": 250.0,
                    "upstream_requests": 2,
                    "unresolved_holds": 1,
                    "revision_warnings": ["model revision metadata unavailable (unverified)"],
                },
            }
        ],
        "comparison": None,
    }
    as_json = json.loads(render_json(report))
    md = render_markdown(as_json)
    assert "50.0%" in md
    assert "250.00" in md
    assert "3.50s" in md
    assert "unverified" in md
    assert callable(build_report)


def test_all_attempt_journal_and_revision_drift(tmp_path):
    from dataclasses import asdict

    from harness.analysis.report import _ledger, _provider_warnings
    from harness.budgets import AdmissionJournal
    from harness.types import RunPolicy

    policy = RunPolicy("practice", 2, 2, 10, 1000, 1)
    journal = AdmissionJournal(tmp_path, policy, resume=False)
    for n in [1, 2]:
        tx = f"send-{n}"
        journal.reserve(tx, 100, f"trial/attempt-{n}")
        if n == 2:
            journal.settle(tx, 25)
        folder = tmp_path / "trials" / "arm" / f"attempt-{n}" / "responses"
        folder.mkdir(parents=True)
        (folder / "1.json").write_text(
            json.dumps({"reply": {"evidence": {"revision": str(n), "fingerprint": str(n)}}})
        )
    ledger = _ledger(tmp_path, {"mode": "live", "policy": asdict(policy)})
    assert ledger["held_tokens"] == 100 and ledger["settled_tokens"] == 25
    warnings = _provider_warnings(tmp_path)
    assert len(warnings) == 2 and all("attempt-2" in msg for msg in warnings)
