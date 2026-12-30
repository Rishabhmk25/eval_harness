"""Unit tests for T1.4b grader assembly and T1.4c command invocation."""

from __future__ import annotations

from pathlib import Path
from unittest.mock import Mock

import pytest

from harness.sandbox import CommandResult, ContainerConfig, ResourceLabels
from harness.scorers.coding import (
    GRADER_PYTEST_CONFIG,
    GRADER_REPORT_PATH,
    CodingScorer,
    InvalidSubmission,
    assemble_grader,
    build_grader_command,
    invoke_grader,
    verify_grader,
)
from harness.tasks import load_task
from harness.types import Submission

TASK_DIR = Path("tasks/practice/is_palindrome")
TASK = load_task(TASK_DIR)


def _fake_grader() -> Mock:
    grader = Mock()
    grader.config = ContainerConfig(
        image="eval-harness-grader:base",
        labels=ResourceLabels(run_id="unit-grader", role="grader"),
    )
    return grader


def test_assemble_stages_starter_submission_then_hidden() -> None:
    grader = _fake_grader()
    sub = Submission(files={"solution.py": "def is_palindrome(s): return True\n"})
    assemble_grader(TASK, TASK_DIR, sub, grader)

    assert grader.stage_files.call_count == 3
    first, second, third = [call.args[0] for call in grader.stage_files.call_args_list]
    assert set(first) == {"solution.py"}
    assert "NotImplementedError" in first["solution.py"].decode("utf-8")
    assert set(second) == {"solution.py"}
    assert "return True" in second["solution.py"].decode("utf-8")
    assert set(third) == {"hidden/test_solution.py"}


def test_assemble_rejects_undeclared_conftest_and_missing_output() -> None:
    grader = _fake_grader()
    with pytest.raises(InvalidSubmission, match="conftest.py"):
        assemble_grader(
            TASK,
            TASK_DIR,
            Submission(files={"solution.py": "ok\n", "conftest.py": "evil\n"}),
            grader,
        )
    grader.stage_files.assert_not_called()

    with pytest.raises(InvalidSubmission, match="Missing declared"):
        assemble_grader(TASK, TASK_DIR, Submission(files={}), grader)
    grader.stage_files.assert_not_called()


def test_assemble_rejects_non_grader_role() -> None:
    agent_like = Mock()
    agent_like.config = ContainerConfig(
        image="eval-harness-react:base",
        labels=ResourceLabels(run_id="wrong-role", role="agent"),
    )
    with pytest.raises(ValueError, match="grader role"):
        assemble_grader(TASK, TASK_DIR, Submission(files={"solution.py": "ok\n"}), agent_like)


def test_build_grader_command_matches_section_2_3() -> None:
    cmd = build_grader_command()
    assert cmd == [
        "env",
        "-u",
        "PYTHONPATH",
        "PYTEST_DISABLE_PLUGIN_AUTOLOAD=1",
        "python",
        "-m",
        "pytest",
        "-q",
        "-p",
        "no:cacheprovider",
        "-c",
        GRADER_PYTEST_CONFIG,
        "--rootdir=/workspace",
        "--confcutdir=/workspace/hidden",
        f"--junitxml={GRADER_REPORT_PATH}",
        "/workspace/hidden/",
    ]


def test_invoke_grader_uses_bounded_run_with_deadline() -> None:
    grader = _fake_grader()
    expected = CommandResult(exit_code=0, stdout="6 passed\n", stderr="")
    grader.run.return_value = expected
    result = invoke_grader(grader, timeout_s=12.0)
    assert result is expected
    grader.run.assert_called_once_with(build_grader_command(), timeout_s=12.0)


def test_verify_grader_skips_report_read_on_timeout() -> None:
    grader = _fake_grader()
    timed_out = CommandResult(exit_code=124, stdout="", stderr="", timed_out=True)
    grade = verify_grader(TASK, grader, timed_out)
    assert grade.correctness is False
    assert grade.reason == "submission_timeout"
    assert grade.evidence["timed_out"] is True
    grader.read_grade_report.assert_not_called()


def test_coding_scorer_tears_down_grader_on_invoke_error() -> None:
    grader = _fake_grader()
    grader.__enter__ = Mock(return_value=grader)
    grader.__exit__ = Mock(return_value=None)
    grader.run.side_effect = RuntimeError("invoke crashed")
    scorer = CodingScorer(TASK_DIR, lambda: grader, timeout_s=5.0)
    scorer._verified = TASK  # type: ignore[assignment]
    with pytest.raises(RuntimeError, match="invoke crashed"):
        scorer.score(TASK, Submission(files={"solution.py": "def is_palindrome(s): return True\n"}))
    grader.__exit__.assert_called_once()
