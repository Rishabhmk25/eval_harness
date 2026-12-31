from __future__ import annotations

import json
from pathlib import Path

import pytest

from harness.tasks import load_task
from harness.types import Grade
from scripts.regrade_outputs import regrade_run


class _FakeScorer:
    def __init__(self, expected_text: str) -> None:
        self.expected_text = expected_text

    def score(self, task, submission) -> Grade:
        ok = all(submission.files[p] == self.expected_text for p in task.output_files)
        return Grade(ok, "passed" if ok else "tests_failed")


def _write_run(
    tmp_path: Path,
    task_key: str,
    task_digest: str,
    trials: list[tuple[str, int, str, bool, dict[str, str]]],
) -> Path:
    run_dir = tmp_path / "run-1"
    run_dir.mkdir()
    manifest = {
        "run_id": "run-1",
        "trials": [
            {"task_key": task_key, "arm_id": arm, "repeat": rep, "task_digest": task_digest}
            for arm, rep, _, _, _ in trials
        ],
    }
    (run_dir / "manifest.json").write_text(json.dumps(manifest), encoding="utf-8")
    for arm, rep, outcome, correct, outputs in trials:
        tdir = run_dir / "trials" / arm / task_key / str(rep) / "attempt-1"
        out_dir = tdir / "outputs"
        out_dir.mkdir(parents=True)
        for rel, text in outputs.items():
            dest = out_dir / rel
            dest.parent.mkdir(parents=True, exist_ok=True)
            dest.write_text(text, encoding="utf-8")
        record = {
            "schema_version": 1,
            "identity": {
                "run_id": "run-1",
                "arm_id": arm,
                "task_key": task_key,
                "repeat": rep,
                "attempt_number": 1,
            },
            "config_hash": "a" * 64,
            "git_commit": "0" * 40,
            "outcome": outcome,
            "reason_code": outcome,
            "correctness": correct,
            "within_budget": outcome == "passed",
            "error_stage": None,
            "timestamps": {},
            "durations": {},
            "scorer_evidence": {},
            "result": None,
        }
        (tdir / "record.json").write_text(json.dumps(record), encoding="utf-8")
        (tdir / "events.jsonl").write_text(
            json.dumps({"seq": 1, "kind": outcome}) + "\n", encoding="utf-8"
        )
    return run_dir


def test_regrade_run_matches_and_detects_mismatches(tmp_path: Path) -> None:
    task_key = "practice/is_palindrome"
    task = load_task(Path("tasks") / task_key)
    out_file = task.output_files[0]

    run_dir = _write_run(
        tmp_path,
        task_key,
        task.task_digest,
        [
            ("react", 0, "limit_exceeded", True, {out_file: "good"}),
            ("direct", 0, "wrong_answer", False, {out_file: "bad"}),
            ("direct", 1, "wrong_answer", True, {out_file: "bad"}),
        ],
    )
    summary = regrade_run(
        run_dir,
        scorer_factory=lambda *_: _FakeScorer("good"),
    )
    assert summary["checked"] == 3
    assert summary["matches"] == 2
    assert summary["mismatches"] == 1
    assert summary["details"][0]["matched"] is True
    assert summary["details"][1]["matched"] is False
    assert summary["details"][2]["matched"] is True


def test_regrade_run_rejects_digest_mismatch(tmp_path: Path) -> None:
    task_key = "practice/is_palindrome"
    task = load_task(Path("tasks") / task_key)
    run_dir = _write_run(
        tmp_path,
        task_key,
        "b" * 64,
        [("react", 0, "passed", True, {task.output_files[0]: "good"})],
    )
    with pytest.raises(ValueError, match="Task digest mismatch"):
        regrade_run(run_dir, scorer_factory=lambda *_: _FakeScorer("good"))

    summary = regrade_run(
        run_dir,
        allow_digest_mismatch=True,
        scorer_factory=lambda *_: _FakeScorer("good"),
    )
    assert summary["checked"] == 1 and summary["matches"] == 1
