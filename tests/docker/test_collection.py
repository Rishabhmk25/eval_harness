"""Exercise the submission boundary in a real agent workspace."""

import uuid
from dataclasses import replace
from pathlib import Path
from unittest.mock import Mock

import pytest

from harness.sandbox import FILE_LIMIT, ContainerConfig, ContainerSandbox, ResourceLabels
from harness.scorers.coding import InvalidSubmission, collect_submission
from harness.tasks import TaskValidationError, load_task

pytestmark = pytest.mark.docker
TASK = load_task(Path("tasks/practice/is_palindrome"))


@pytest.fixture
def agent() -> ContainerSandbox:
    return ContainerSandbox(
        ContainerConfig(
            image="eval-harness-react:base",
            labels=ResourceLabels(run_id=uuid.uuid4().hex, role="agent"),
        )
    )


@pytest.mark.parametrize(
    "setup",
    [
        "pass",
        "os.mkdir('solution.py')",
        "os.mkfifo('solution.py')",
        "os.symlink('other', 'solution.py')",
        "os.link('other', 'solution.py')",
        "open('solution.py','wb').write(bytes([255]))",
        "open('solution.py','wb').truncate(1048577)",
        "os.mkdir('real'); os.symlink('real','nested')",
    ],
)
def test_invalid_files_never_reach_grader(agent: ContainerSandbox, setup: str) -> None:
    grade = Mock()
    with agent:
        agent.write_file("other", "valid")
        path = "nested/other" if "nested" in setup else "solution.py"
        if "nested" in setup:
            agent.write_file("placeholder", "ok")
            setup += "; os.rename('placeholder','real/other')"
        result = agent.exec(["python", "-c", "import os\n" + setup], timeout_s=5)
        assert result.returncode == 0, result.stderr
        task = replace(TASK, output_files=("other", path))
        with pytest.raises(InvalidSubmission):
            grade(task, collect_submission(task, agent))
        assert agent.container_id is None
    grade.assert_not_called()


@pytest.mark.parametrize("paths", [("a", "a"), ("a", "a/b"), ("../a",), ("conftest.py",)])
def test_invalid_contract(agent: ContainerSandbox, paths: tuple[str, ...]) -> None:
    with agent, pytest.raises(TaskValidationError):
        collect_submission(replace(TASK, output_files=paths), agent)


@pytest.mark.parametrize("extra", [0, 1])
def test_total_byte_limit(agent: ContainerSandbox, extra: int) -> None:
    paths = tuple(str(i) for i in range(6))
    task = replace(TASK, output_files=paths)
    with agent:
        agent.stage_files(dict.fromkeys(paths[:5], "π".encode() * (FILE_LIMIT // 2)))
        agent.write_bytes("5", b"x" * extra)
        agent.write_file("conftest.py", "undeclared")
        if extra:
            with pytest.raises(InvalidSubmission, match="byte limit"):
                collect_submission(task, agent)
            return
        submission = collect_submission(task, agent, final_answer="done")
        assert agent.container_id is None
        assert tuple(submission.files) == paths
        assert submission.files["5"] == ""
        assert submission.final_answer == "done"
        assert submission.files["0"] == "π" * (FILE_LIMIT // 2)
