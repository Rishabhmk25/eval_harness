"""Docker integration tests for T1.4b grader assembly and T1.4c invocation."""

from __future__ import annotations

import shutil
import uuid
from pathlib import Path

import pytest

from harness.sandbox import ContainerConfig, ContainerSandbox, ResourceLabels
from harness.scorers.coding import (
    BrokenGrader,
    CodingScorer,
    assemble_grader,
    collect_submission,
    invoke_grader,
    verify_grader,
)
from harness.tasks import load_task
from harness.types import Submission

pytestmark = pytest.mark.docker
TASK_DIR = Path("tasks/practice/is_palindrome")
TASK = load_task(TASK_DIR)


def _new_sandbox(role: str, image: str) -> ContainerSandbox:
    return ContainerSandbox(
        ContainerConfig(
            image=f"eval-harness-{image}:base",
            labels=ResourceLabels(run_id=f"t14bc-{uuid.uuid4().hex[:8]}", role=role),
        )
    )


def test_undeclared_conftest_never_reaches_grader() -> None:
    agent = _new_sandbox("agent", "react")
    with agent:
        agent.write_bytes("solution.py", (TASK_DIR / "solution" / "solution.py").read_bytes())
        agent.write_file("conftest.py", "raise RuntimeError('should never be copied')\n")
        submission = collect_submission(TASK, agent)

    assert set(submission.files) == {"solution.py"}

    grader = _new_sandbox("grader", "grader")
    with grader:
        assemble_grader(TASK, TASK_DIR, submission, grader)
        check = grader.exec(["test", "!", "-e", "/workspace/conftest.py"], timeout_s=5.0)
        assert check.returncode == 0
        res = invoke_grader(grader, timeout_s=30.0)
        assert res.exit_code == 0, f"stdout:\n{res.stdout}\nstderr:\n{res.stderr}"


def test_both_controls_run_through_collect_assemble_invoke() -> None:
    assert TASK.expected_tests and len(TASK.expected_tests) == 6
    exit_codes: dict[str, int] = {}

    for label, source in (
        ("reference", TASK_DIR / "solution" / "solution.py"),
        ("starter", TASK_DIR / "starter" / "solution.py"),
    ):
        agent = _new_sandbox("agent", "react")
        with agent:
            agent.write_bytes("solution.py", source.read_bytes())
            submission = collect_submission(TASK, agent)

        grader = _new_sandbox("grader", "grader")
        with grader:
            assemble_grader(TASK, TASK_DIR, submission, grader)
            res = invoke_grader(grader, timeout_s=30.0)
            assert "ImportError" not in res.stdout + res.stderr
            assert "ModuleNotFoundError" not in res.stdout + res.stderr
            grade = verify_grader(TASK, grader, res)
            assert grade.evidence["inventory_matches"]
            assert grade.evidence["tests"] == 6
            assert grade.evidence["errors"] == grade.evidence["skipped"] == 0
            assert grade.evidence["failures"] == (0 if label == "reference" else 6)
            assert grade.correctness is (label == "reference")
            if label == "starter":
                assert (
                    grader.read_grade_report().count(b'<failure message="NotImplementedError') == 6
                )
            exit_codes[label] = res.exit_code

    assert exit_codes == {"reference": 0, "starter": 1}


def fresh_grader() -> ContainerSandbox:
    return _new_sandbox("grader", "grader")


@pytest.mark.parametrize(
    "files",
    [
        {},
        {"solution.py": ""},
        {"solution.py": "def broken("},
        {"solution.py": "def is_palindrome(s): return False"},
        {"solution.py": "import os; os._exit(0)"},
    ],
)
def test_bad_submission_fails_with_passing_control(files: dict[str, str]) -> None:
    scorer = CodingScorer(TASK_DIR, fresh_grader)
    assert scorer.score(TASK, Submission(files)).correctness is False


def test_broken_reference_blocks_pack(tmp_path: Path) -> None:
    root = tmp_path / "practice" / "is_palindrome"
    shutil.copytree(TASK_DIR, root)
    (root / "solution/solution.py").write_text("import missing_reference_dependency")
    scorer = CodingScorer(root, fresh_grader)
    with pytest.raises(BrokenGrader, match="Reference failed"):
        scorer.score(load_task(root), Submission({}))
