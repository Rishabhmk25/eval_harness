"""T1.7.5 end-to-end check: all five outcomes through fakes with artifact inspection."""

from __future__ import annotations

import json
import subprocess
import uuid
from pathlib import Path
from typing import Any

import pytest

from harness.adapters.react import ReActAdapter, ReActConfig
from harness.artifacts import load_record
from harness.llm import FakeLLM, TransientLLMError
from harness.runner import AttemptIdentity, run_single_attempt
from harness.sandbox import ContainerConfig, ContainerSandbox, ResourceLabels
from harness.scorers.coding import CodingScorer
from harness.tasks import load_task
from harness.types import AgentResult, Limits, PublicTask, Reply, TrialContext, Usage

pytestmark = pytest.mark.docker
TASK_DIR = Path("tasks/practice/is_palindrome")
TASK = load_task(TASK_DIR)


def _reply(content: str | None, tool_calls: list[dict[str, Any]] | None = None) -> Reply:
    msg: dict[str, Any] = {"role": "assistant", "content": content}
    if tool_calls is not None:
        msg["tool_calls"] = tool_calls
    return Reply(
        message=msg,
        usage=Usage(prompt_tokens=10, completion_tokens=5, model_calls=1, upstream_requests=1),
    )


class _CrashingAdapter:
    def solve(self, task: PublicTask, ctx: TrialContext) -> AgentResult:
        raise RuntimeError("synthetic solver crash")


def test_all_five_outcomes_end_to_end_with_trace_and_cleanup(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    fake_secret = "sk-synthetic-secret-must-never-appear-in-artifacts"
    monkeypatch.setenv("NVIDIA_API_KEY", fake_secret)

    run_id = f"t175-{uuid.uuid4().hex[:8]}"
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
    ref_code = (TASK_DIR / "solution" / "solution.py").read_text(encoding="utf-8")

    def identity(repeat: int) -> AttemptIdentity:
        return AttemptIdentity(
            run_id=run_id,
            arm_id="react",
            task_key=TASK.task_key,
            repeat=repeat,
            attempt_number=1,
        )

    # 1. passed
    passed_exec = run_single_attempt(
        identity(0),
        TASK,
        TASK_DIR,
        ReActAdapter(),
        FakeLLM(
            [
                _reply(
                    None,
                    tool_calls=[
                        {
                            "id": "tc-write-pass",
                            "function": {
                                "name": "write_file",
                                "arguments": json.dumps({"path": "solution.py", "text": ref_code}),
                            },
                        }
                    ],
                ),
                _reply("Solved."),
            ]
        ),
        agent_factory,
        scorer,
        runs_dir=tmp_path,
        config_hash="cfg-t175",
        git_commit="test",
    )

    # 2. wrong_answer
    wrong_exec = run_single_attempt(
        identity(1),
        TASK,
        TASK_DIR,
        ReActAdapter(),
        FakeLLM(
            [
                _reply(
                    None,
                    tool_calls=[
                        {
                            "id": "tc-write-wrong",
                            "function": {
                                "name": "write_file",
                                "arguments": json.dumps(
                                    {
                                        "path": "solution.py",
                                        "text": "def is_palindrome(s): return False\n",
                                    }
                                ),
                            },
                        }
                    ],
                ),
                _reply("Done."),
            ]
        ),
        agent_factory,
        scorer,
        runs_dir=tmp_path,
    )

    # 3. limit_exceeded (1 allowed call, still requests a tool turn)
    limit_exec = run_single_attempt(
        identity(2),
        TASK,
        TASK_DIR,
        ReActAdapter(ReActConfig(max_model_calls=1)),
        FakeLLM(
            [
                _reply(
                    None,
                    tool_calls=[
                        {
                            "id": "tc-limit",
                            "function": {
                                "name": "write_file",
                                "arguments": json.dumps({"path": "solution.py", "text": ref_code}),
                            },
                        }
                    ],
                )
            ]
        ),
        agent_factory,
        scorer,
        limits=Limits(
            max_model_calls=1,
            max_tokens=1000,
            active_timeout_s=60.0,
            hard_timeout_s=90.0,
            grade_timeout_s=30.0,
        ),
        runs_dir=tmp_path,
    )

    # 4. agent_crash
    crash_exec = run_single_attempt(
        identity(3),
        TASK,
        TASK_DIR,
        _CrashingAdapter(),
        FakeLLM([]),
        agent_factory,
        scorer,
        runs_dir=tmp_path,
    )

    # 5. infra_error
    infra_exec = run_single_attempt(
        identity(4),
        TASK,
        TASK_DIR,
        ReActAdapter(),
        FakeLLM([TransientLLMError("upstream down", status_code=503)]),
        agent_factory,
        scorer,
        runs_dir=tmp_path,
    )

    outcomes = [
        passed_exec.record.outcome if passed_exec.record else None,
        wrong_exec.record.outcome if wrong_exec.record else None,
        limit_exec.record.outcome if limit_exec.record else None,
        crash_exec.record.outcome if crash_exec.record else None,
        infra_exec.record.outcome if infra_exec.record else None,
    ]
    assert outcomes == ["passed", "wrong_answer", "limit_exceeded", "agent_crash", "infra_error"]

    # Inspect the saved passed trace for tool IDs, grade evidence, and absent secrets.
    attempt_dir = tmp_path / run_id / "trials" / "react" / TASK.task_key / "0" / "attempt-1"
    loaded = load_record(attempt_dir)
    assert loaded is not None and loaded.outcome == "passed"

    events = [
        json.loads(line)
        for line in (attempt_dir / "events.jsonl").read_text(encoding="utf-8").splitlines()
    ]
    assert any(e["kind"] == "tool_result" and e["call_id"] == "tc-write-pass" for e in events)
    assert [e["seq"] for e in events] == list(range(1, len(events) + 1))

    grade_data = json.loads((attempt_dir / "grade.json").read_text(encoding="utf-8"))
    assert grade_data["correctness"] is True
    assert grade_data["evidence"]["tests"] == 6
    assert grade_data["evidence"]["inventory_matches"] is True

    # Ensure the fake secret never leaked into any saved artifact file.
    for artifact in tmp_path.rglob("*"):
        if artifact.is_file():
            assert fake_secret not in artifact.read_text(encoding="utf-8", errors="replace")

    # Confirm zero leaked containers.
    assert created
    for cid in created:
        ps = subprocess.run(
            ["docker", "ps", "-aq", "--filter", f"id={cid}"],
            capture_output=True,
            text=True,
            timeout=30,
            check=True,
        )
        assert ps.stdout.strip() == "", f"Leaked container {cid}"
