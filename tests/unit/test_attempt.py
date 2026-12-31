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


@pytest.mark.parametrize(
    ("details", "expected", "reason"),
    [
        ({}, "passed", "passed"),
        ({"grade": Grade(False, "tests_failed")}, "wrong_answer", "tests_failed"),
        ({"grade": Grade(False, "submission_timeout")}, "wrong_answer", "submission_timeout"),
        ({"grade": Grade(None, "grader_error")}, "infra_error", "grader_error"),
        ({"solver_crashed": True, "grade": None}, "agent_crash", "agent_crash"),
        (
            {"exit_code": 137, "limit_reason": "active_timeout", "runner_stop_signal": "SIGKILL"},
            "limit_exceeded",
            "active_timeout",
        ),
        ({"exit_code": 137, "oom_killed": True}, "limit_exceeded", "agent_memory_limit"),
        ({"exit_code": 137, "infra_reason": "daemon_loss"}, "infra_error", "daemon_loss"),
        ({"exit_code": 137}, None, "unknown_termination"),
        ({"grade": Grade(None, "unknown_termination")}, None, "unknown_termination"),
        (
            {
                "limit_reason": "max_tokens",
                "error_stage": "grade",
                "infra_reason": "grader_error",
                "grade": None,
            },
            "limit_exceeded",
            "max_tokens",
        ),
    ],
)
def test_classify(details, expected, reason):
    from dataclasses import replace

    from harness.runner import AttemptExecution, classify_attempt
    from harness.types import AgentResult

    result = AgentResult("done", "final_answer", 1, Usage(model_calls=1), {})
    execution = AttemptExecution(
        _identity(), result, Submission({"solution.py": "ok"}), Grade(True, "passed")
    )
    record = classify_attempt(replace(execution, **details))
    assert (record.outcome, record.reason_code) == (expected, reason)
    if reason == "active_timeout":
        assert record.correctness is True and record.within_budget is False


def _save(root: Path):
    from harness.types import Limits

    return run_single_attempt(
        _identity(),
        TASK,
        TASK_DIR,
        ReActAdapter(),
        FakeLLM([_reply("done")]),
        lambda labels: _FakeAgent(),
        _FakeScorer(),
        runs_dir=root,
        config_hash="frozen",
        git_commit="abc",
        limits=Limits(1, 10, 5, 30, 5),
    )


def test_ordered_artifacts_and_last_allowed_call(tmp_path):
    from harness.artifacts import load_record

    result = _save(tmp_path)
    path = tmp_path / "r1/trials/react/practice/is_palindrome/0/attempt-1"
    record = load_record(path)
    assert record == result.record
    assert record.within_budget and record.outcome == "wrong_answer"
    assert record.config_hash == "frozen" and record.git_commit == "abc"
    assert (path / "outputs/solution.py").read_bytes() == (
        TASK_DIR / "starter/solution.py"
    ).read_bytes()
    events = path / "events.jsonl"
    rows = [json.loads(line) for line in events.read_text().splitlines()]
    assert [r["seq"] for r in rows] == list(range(1, len(rows) + 1))
    assert all(r["attempt_key"] == _identity().attempt_key for r in rows)
    assert [r["kind"] for r in rows] == [
        "setup",
        "solve",
        "model_request",
        "model_response",
        "collect",
        "grade",
        "wrong_answer",
    ]
    with pytest.raises(FileExistsError):
        _save(tmp_path)
    assert load_record(path) == record
    events.write_bytes(events.read_bytes()[:-2])
    assert load_record(path) is None


def test_interrupted_publication(tmp_path, monkeypatch):
    from harness.artifacts import load_record

    original = Path.replace

    def interrupt(source, target):
        if target.name == "record.json":
            assert (target.parent / "grade.json").is_file()
            assert (target.parent / "outputs/solution.py").is_file()
            assert (target.parent / "events.jsonl").is_file()
            raise KeyboardInterrupt
        return original(source, target)

    monkeypatch.setattr(Path, "replace", interrupt)
    with pytest.raises(KeyboardInterrupt):
        _save(tmp_path)
    path = next(tmp_path.rglob("attempt-1"))
    assert (path / "record.tmp").exists()
    assert not (path / "record.json").exists()
    assert load_record(path) is None


@pytest.mark.parametrize("failed_diagnostic", [False, True])
def test_timed_out_solver_retains_primary_outcome(tmp_path, failed_diagnostic):
    from harness.artifacts import load_record
    from harness.types import AgentResult

    adapter = Mock()
    adapter.solve.return_value = AgentResult(None, "active_timeout", 1, Usage(), {})
    scorer = Mock()
    if failed_diagnostic:
        scorer.score.side_effect = OSError("grader unavailable")
    else:
        scorer.score.return_value = Grade(True, "passed")

    run_single_attempt(
        _identity(),
        TASK,
        TASK_DIR,
        adapter,
        FakeLLM([]),
        lambda labels: _FakeAgent(),
        scorer,
        runs_dir=tmp_path,
    )
    record = load_record(next(tmp_path.rglob("attempt-1")))
    assert record.outcome == "limit_exceeded"
    assert record.reason_code == "active_timeout"
    assert record.correctness is (None if failed_diagnostic else True)


def test_replay_retains_virtual_deadline_and_rejects_output_or_outcome_change(tmp_path):
    from dataclasses import replace

    from harness.artifacts import AttemptWriter, ReplayError
    from harness.cache import RecordingLLM, ReplayLLM, ReplayWriter
    from harness.planner import plan_experiment
    from harness.types import Limits

    arm = plan_experiment(Path("experiments/smoke.yaml")).arms[0]
    original = AttemptWriter(tmp_path, _identity(), 0.0)
    now = 0.0
    original.clock = lambda: now

    def delayed_reply(*args):
        nonlocal now
        now = 7.0
        return _reply("done")

    def execute(writer, llm):
        return run_single_attempt(
            writer.identity,
            TASK,
            TASK_DIR,
            ReActAdapter(clock=writer.clock),
            llm,
            lambda _: _FakeAgent(),
            _FakeScorer(),
            writer=writer,
            limits=Limits(1, 10, 5, 30, 5),
        )

    recorded = RecordingLLM(Mock(chat=delayed_reply), original, arm)
    source = execute(original, recorded).record
    assert source.reason_code == "active_timeout"

    def replay(run_id, record):
        writer = ReplayWriter(
            tmp_path, replace(_identity(), run_id=run_id), _identity(), original.path, record
        )
        return execute(writer, ReplayLLM(_identity(), original.path, writer, arm)).record

    result = replay("rerun", source)
    assert result.durations["active_s"] == 7.0
    assert result.reason_code == "active_timeout" and result.outcome == "limit_exceeded"
    with pytest.raises(ReplayError, match="outcome mismatch"):
        replay("changed", replace(source, outcome="passed"))
    (original.path / "outputs/solution.py").write_text("changed")
    with pytest.raises(ReplayError, match="event 5: output digest mismatch"):
        replay("tampered", source)


def test_no_tool_or_next_request_after_hard_deadline(tmp_path):
    from harness.artifacts import AttemptWriter
    from harness.types import Limits

    writer = AttemptWriter(tmp_path, _identity(), 0)
    now = 0
    writer.clock = lambda: now

    def chat(*args):
        nonlocal now
        now = 6
        return _reply(
            None,
            [
                {
                    "id": "late",
                    "function": {
                        "name": "run_command",
                        "arguments": '{"argv":["true"],"timeout_s":123}',
                    },
                }
            ],
        )

    llm = Mock(chat=Mock(side_effect=chat))
    agent = _FakeAgent()
    agent.run = Mock()
    execution = run_single_attempt(
        _identity(),
        TASK,
        TASK_DIR,
        ReActAdapter(clock=writer.clock),
        llm,
        lambda _: agent,
        _FakeScorer(),
        writer=writer,
        limits=Limits(4, 1000, 3, 5, 1),
    )
    agent.run.assert_not_called()
    llm.chat.assert_called_once()
    assert execution.record.reason_code == "hard_timeout"


def test_direct_null_output_replay(tmp_path):
    from dataclasses import replace

    from harness.adapters.direct import DirectAdapter
    from harness.artifacts import AttemptWriter
    from harness.cache import RecordingLLM, ReplayLLM, ReplayWriter
    from harness.planner import plan_experiment

    arm = plan_experiment(Path("experiments/agents.yaml")).arms[1]
    identity = replace(_identity(), arm_id="direct")
    source = AttemptWriter(tmp_path, identity, 0)

    def execute(writer, llm):
        return run_single_attempt(
            writer.identity,
            TASK,
            TASK_DIR,
            DirectAdapter(),
            llm,
            lambda _: _FakeAgent(),
            _FakeScorer(),
            writer=writer,
        ).record

    result = execute(source, RecordingLLM(FakeLLM([_reply(None)]), source, arm))
    assert result.outcome == "wrong_answer" and result.reason_code == "missing_output"
    replay = ReplayWriter(
        tmp_path, replace(identity, run_id="derived"), identity, source.path, result
    )
    derived = execute(replay, ReplayLLM(identity, source.path, replay, arm))
    assert derived.reason_code == "missing_output" and derived.result.usage.replay_hits == 1
