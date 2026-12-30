"""Docker integration test for T1.7.1–T1.7.2 single-attempt execution."""

from __future__ import annotations

import json
import subprocess
import uuid
from pathlib import Path

import pytest

from harness.adapters.react import ReActAdapter
from harness.llm import FakeLLM
from harness.runner import AttemptIdentity, run_single_attempt
from harness.sandbox import ContainerConfig, ContainerSandbox, ResourceLabels
from harness.scorers.coding import CodingScorer
from harness.tasks import load_task
from harness.types import Reply, Usage

pytestmark = pytest.mark.docker
TASK_DIR = Path("tasks/practice/is_palindrome")
TASK = load_task(TASK_DIR)


def _reply(content: str | None, tool_calls: list[dict[str, object]] | None = None) -> Reply:
    msg: dict[str, object] = {"role": "assistant", "content": content}
    if tool_calls is not None:
        msg["tool_calls"] = tool_calls
    return Reply(
        message=msg,
        usage=Usage(prompt_tokens=10, completion_tokens=5, model_calls=1, upstream_requests=1),
    )


def test_single_attempt_scripted_pass_and_wrong_answer() -> None:
    run_id = f"t17-{uuid.uuid4().hex[:8]}"
    created: list[str] = []

    def track(sb: ContainerSandbox) -> ContainerSandbox:
        orig_start = sb.start

        def tracked_start() -> str:
            cid = orig_start()
            created.append(cid)
            return cid

        sb.start = tracked_start  # type: ignore[method-assign]
        return sb

    def agent_factory(labels: ResourceLabels) -> ContainerSandbox:
        return track(
            ContainerSandbox(ContainerConfig(image="eval-harness-react:base", labels=labels))
        )

    def grader_factory() -> ContainerSandbox:
        return track(
            ContainerSandbox(
                ContainerConfig(
                    image="eval-harness-grader:base",
                    labels=ResourceLabels(run_id=run_id, role="grader"),
                )
            )
        )

    scorer = CodingScorer(TASK_DIR, grader_factory)
    grades = {}
    for label, source in (
        ("pass", (TASK_DIR / "solution" / "solution.py").read_text(encoding="utf-8")),
        ("wrong", "def is_palindrome(s: str) -> bool:\n    return False\n"),
    ):
        llm = FakeLLM(
            [
                _reply(
                    None,
                    tool_calls=[
                        {
                            "id": f"w-{label}",
                            "function": {
                                "name": "write_file",
                                "arguments": json.dumps({"path": "solution.py", "text": source}),
                            },
                        }
                    ],
                ),
                _reply("Done."),
            ]
        )
        identity = AttemptIdentity(
            run_id=run_id,
            arm_id="react",
            task_key=TASK.task_key,
            repeat=0 if label == "pass" else 1,
            attempt_number=1,
        )
        execution = run_single_attempt(
            identity, TASK, TASK_DIR, ReActAdapter(), llm, agent_factory, scorer
        )
        assert execution.grade is not None
        grades[label] = execution.grade.correctness

    assert grades == {"pass": True, "wrong": False}
    for cid in created:
        ps = subprocess.run(
            ["docker", "ps", "-aq", "--filter", f"id={cid}"],
            capture_output=True,
            text=True,
            timeout=30,
            check=True,
        )
        assert ps.stdout.strip() == "", f"Leaked container {cid}"
