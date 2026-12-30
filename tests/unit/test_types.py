"""Unit tests for T1.2.1–T1.2.2 shared types and versioned JSON serialization."""

from __future__ import annotations

import json

import pytest

from harness.sandbox import CommandResult
from harness.types import (
    SCHEMA_VERSION,
    AgentResult,
    Attempt,
    PublicTask,
    Task,
    UnsupportedSchemaError,
    Usage,
    attempt_from_json,
    attempt_to_json,
)


def test_public_task_excludes_private_paths() -> None:
    task = Task(
        pack="practice",
        id="is_palindrome",
        split="practice",
        prompt="Implement is_palindrome",
        output_files=("solution.py",),
        scorer="pytest",
        task_digest="abc123",
        expected_tests=("test_solution.py::test_empty",),
    )
    pub = task.to_public()
    assert isinstance(pub, PublicTask)
    assert pub.task_key == "practice/is_palindrome"
    assert pub.output_files == ("solution.py",)
    assert not hasattr(pub, "expected_tests")
    assert not hasattr(pub, "task_digest")
    assert not hasattr(pub, "hidden_dir")


def test_command_result_is_reused_from_sandbox() -> None:
    res = CommandResult(exit_code=0, stdout="ok", stderr="")
    assert res.exit_code == 0
    assert res.stdout_truncated is False


def test_complete_attempt_round_trip() -> None:
    attempt = Attempt(
        identity={
            "run_id": "run-1",
            "arm_id": "react",
            "task_key": "practice/is_palindrome",
            "repeat": 0,
            "attempt_number": 1,
        },
        schema_version=SCHEMA_VERSION,
        config_hash="cfg-hash",
        git_commit="abc",
        timestamps={"start_utc": "2026-12-30T00:00:00Z", "end_utc": "2026-12-30T00:00:02Z"},
        durations={"active_s": 2.0, "wall_s": 2.1},
        outcome="passed",
        reason_code="ok",
        correctness=True,
        within_budget=True,
        result=AgentResult(
            final_answer="Done",
            stop_reason="final_answer",
            iterations=2,
            usage=Usage(
                prompt_tokens=100,
                completion_tokens=40,
                model_calls=2,
                upstream_requests=2,
                tool_calls=1,
                replay_hits=0,
                source="provider",
            ),
            output_manifest={"solution.py": "sha256:deadbeef"},
            trace_ref="events.jsonl",
        ),
        scorer_evidence={"passed": 6, "total": 6},
    )
    raw = attempt_to_json(attempt)
    assert attempt_from_json(raw) == attempt


def test_early_failure_preserves_unknown_usage() -> None:
    attempt = Attempt(
        identity={"run_id": "run-2", "arm_id": "react", "task_key": "x/y", "repeat": 0},
        outcome=None,
        reason_code="interrupted_before_start",
        correctness=None,
        within_budget=None,
        result=AgentResult(
            final_answer=None,
            stop_reason="interrupted",
            iterations=0,
            usage=Usage(),  # All counts unknown (None)
            output_manifest={},
        ),
        error_stage="setup",
    )
    loaded = attempt_from_json(attempt_to_json(attempt))
    assert loaded.outcome is None
    assert loaded.result is not None
    assert loaded.result.usage.prompt_tokens is None
    assert loaded.result.usage.completion_tokens is None
    assert loaded.result.usage.model_calls is None


def test_rejects_unsupported_schema_version() -> None:
    payload = json.dumps({"schema_version": 99, "identity": {"run_id": "r"}})
    with pytest.raises(UnsupportedSchemaError, match="99"):
        attempt_from_json(payload)
