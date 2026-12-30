"""Unit tests for T1.7.1–T1.7.2 single-attempt lifecycle and execution."""

from __future__ import annotations

import json
from pathlib import Path
from unittest.mock import Mock

import pytest

from harness.adapters.react import ReActAdapter
from harness.llm import FakeLLM
from harness.runner import AttemptIdentity, run_single_attempt
from harness.sandbox import CommandResult
from harness.tasks import load_task
from harness.types import Grade, Reply, Submission, Task, Usage

TASK_DIR = Path("tasks/practice/is_palindrome")
TASK = load_task(TASK_DIR)


class _FakeAgent:
    def __init__(self, *, fail_stage: bool = False) -> None:
        self.fail_stage = fail_stage
        self.files: dict[str, str] = {}
        self.exited = False
        self.staged = False
        self.container_id: str | None = "fake-agent-1"

    def __enter__(self) -> _FakeAgent:
        return self

    def __exit__(self, exc_type: object, exc: object, tb: object) -> None:
        self.exited = True
        self.container_id = None

    def stage_files(self, files: dict[str, bytes]) -> None:
        if self.fail_stage:
            raise RuntimeError("stage failed")
        self.staged = True
        for k, v in files.items():
            self.files[k] = v.decode("utf-8")

    def read_file(self, path: str) -> str:
        return self.files[path]

    def read_bytes(self, path: str) -> bytes:
        return self.files[path].encode("utf-8")

    def write_file(self, path: str, text: str) -> None:
        self.files[path] = text

    def run(self, argv: list[str], timeout_s: float) -> CommandResult:
        return CommandResult(exit_code=0, stdout="", stderr="")

    def collecting(self) -> _FakeAgent:
        return self


class _FakeScorer:
    def score(self, task: Task, submission: Submission) -> Grade:
        code = submission.files.get("solution.py", "")
        ok = "casefold" in code
        return Grade(correctness=ok, reason="passed" if ok else "tests_failed")


def _reply(content: str | None, tool_calls: list[dict[str, object]] | None = None) -> Reply:
    msg: dict[str, object] = {"role": "assistant", "content": content}
    if tool_calls is not None:
        msg["tool_calls"] = tool_calls
    return Reply(
        message=msg,
        usage=Usage(prompt_tokens=5, completion_tokens=5, model_calls=1, upstream_requests=1),
    )


def _identity(attempt_number: int = 1) -> AttemptIdentity:
    return AttemptIdentity(
        run_id="r1",
        arm_id="react",
        task_key="practice/is_palindrome",
        repeat=0,
        attempt_number=attempt_number,
    )


def test_setup_exception_cleans_up_agent_container() -> None:
    agent = _FakeAgent(fail_stage=True)
    scorer = Mock()
    with pytest.raises(RuntimeError, match="stage failed"):
        run_single_attempt(
            _identity(),
            TASK,
            TASK_DIR,
            ReActAdapter(),
            FakeLLM([]),
            lambda _labels: agent,  # type: ignore[arg-type,return-value]
            scorer,
        )
    assert agent.exited is True
    scorer.score.assert_not_called()


def test_scripted_pass_and_wrong_answer_produce_different_grades() -> None:
    results = []
    for code in (
        "def is_palindrome(s): return ''.join(c.casefold() for c in s if c.isalnum()) == "
        "''.join(c.casefold() for c in s if c.isalnum())[::-1]\n",
        "def is_palindrome(s): return False\n",
    ):
        agent = _FakeAgent()
        llm = FakeLLM(
            [
                _reply(
                    None,
                    tool_calls=[
                        {
                            "id": "w1",
                            "function": {
                                "name": "write_file",
                                "arguments": json.dumps({"path": "solution.py", "text": code}),
                            },
                        }
                    ],
                ),
                _reply("Done"),
            ]
        )
        res = run_single_attempt(
            _identity(),
            TASK,
            TASK_DIR,
            ReActAdapter(),
            llm,
            lambda _labels, a=agent: a,  # type: ignore[misc,arg-type,return-value]
            _FakeScorer(),
        )
        assert agent.staged is True
        assert agent.exited is True
        results.append(res)

    assert results[0].grade is not None and results[0].grade.correctness is True
    assert results[1].grade is not None and results[1].grade.correctness is False
