"""Unit tests for T1.6 ReAct adapter."""

from __future__ import annotations

import json
from typing import Any

from harness.adapters.react import ReActAdapter, ReActConfig
from harness.llm import FakeLLM
from harness.sandbox import CommandResult
from harness.types import Event, Limits, PublicTask, Reply, Usage


class InMemorySandbox:
    def __init__(self) -> None:
        self.files: dict[str, str] = {}
        self.commands: list[tuple[list[str], float]] = []

    def write_file(self, path: str, text: str) -> None:
        self.files[path] = text

    def read_file(self, path: str) -> str:
        if path not in self.files:
            raise FileNotFoundError(path)
        return self.files[path]

    def run(self, argv: list[str], timeout_s: float) -> CommandResult:
        self.commands.append((list(argv), timeout_s))
        return CommandResult(exit_code=0, stdout="ran ok\n", stderr="")


class _TrialCtx:
    def __init__(self, sandbox: InMemorySandbox, llm: FakeLLM) -> None:
        self.sandbox = sandbox
        self.llm = llm


def _reply(
    content: str | None,
    *,
    tool_calls: list[dict[str, Any]] | None = None,
    prompt_tokens: int = 10,
    completion_tokens: int = 5,
) -> Reply:
    msg: dict[str, Any] = {"role": "assistant", "content": content}
    if tool_calls is not None:
        msg["tool_calls"] = tool_calls
    return Reply(
        message=msg,
        usage=Usage(
            prompt_tokens=prompt_tokens,
            completion_tokens=completion_tokens,
            model_calls=1,
            upstream_requests=1,
        ),
    )


def _task(*, max_model_calls: int = 5) -> PublicTask:
    return PublicTask(
        task_key="practice/is_palindrome",
        prompt="Implement is_palindrome in solution.py.",
        output_files=("solution.py",),
        limits=Limits(
            max_model_calls=max_model_calls,
            max_tokens=1000,
            active_timeout_s=60.0,
            hard_timeout_s=120.0,
            grade_timeout_s=30.0,
        ),
    )


def test_react_write_then_read_and_run_command() -> None:
    sandbox = InMemorySandbox()
    llm = FakeLLM(
        [
            _reply(
                None,
                tool_calls=[
                    {
                        "id": "call-w",
                        "function": {
                            "name": "write_file",
                            "arguments": json.dumps({"path": "solution.py", "text": "x = 42\n"}),
                        },
                    },
                    {
                        "id": "call-r",
                        "function": {
                            "name": "read_file",
                            "arguments": json.dumps({"path": "solution.py"}),
                        },
                    },
                    {
                        "id": "call-c",
                        "function": {
                            "name": "run_command",
                            "arguments": json.dumps({"argv": ["python", "-V"], "timeout_s": 5}),
                        },
                    },
                ],
            ),
            _reply("All done."),
        ]
    )
    events: list[Event] = []
    adapter = ReActAdapter(attempt_key="att-1", on_event=events.append)
    result = adapter.solve(_task(), _TrialCtx(sandbox, llm))

    assert result.stop_reason == "final_answer"
    assert result.final_answer == "All done."
    assert result.iterations == 2
    assert result.usage.model_calls == 2
    assert result.usage.tool_calls == 3
    assert result.usage.prompt_tokens == 20
    assert result.usage.completion_tokens == 10
    assert "solution.py" in result.output_manifest

    # Second call received all three tool results matching requested IDs in order.
    msgs = llm.calls[1]["messages"]
    tool_msgs = [m for m in msgs if m["role"] == "tool"]
    assert [m["tool_call_id"] for m in tool_msgs] == ["call-w", "call-r", "call-c"]
    assert tool_msgs[1]["content"] == "x = 42\n"
    assert json.loads(tool_msgs[2]["content"])["stdout"] == "ran ok\n"
    assert any(e.kind == "tool_result" and e.call_id == "call-r" for e in events)


def test_react_handles_malformed_and_unknown_tool_calls_and_recovers() -> None:
    sandbox = InMemorySandbox()
    llm = FakeLLM(
        [
            _reply(
                None,
                tool_calls=[
                    {
                        "id": "bad-json",
                        "function": {"name": "read_file", "arguments": "{not valid json"},
                    },
                    {
                        "id": "unknown-tool",
                        "function": {"name": "delete_host", "arguments": "{}"},
                    },
                ],
            ),
            _reply("Recovered cleanly."),
        ]
    )
    adapter = ReActAdapter()
    result = adapter.solve(_task(), _TrialCtx(sandbox, llm))
    assert result.stop_reason == "final_answer"
    assert result.final_answer == "Recovered cleanly."
    tool_msgs = [m for m in llm.calls[1]["messages"] if m["role"] == "tool"]
    assert [m["tool_call_id"] for m in tool_msgs] == ["bad-json", "unknown-tool"]
    assert "malformed JSON" in tool_msgs[0]["content"]
    assert "unknown tool" in tool_msgs[1]["content"]


def test_react_exact_limit_completion_and_extra_call_refusal() -> None:
    # Exact limit: 2nd call returns final answer with max_model_calls == 2 -> final_answer.
    sandbox = InMemorySandbox()
    llm_exact = FakeLLM(
        [
            _reply(
                None,
                tool_calls=[
                    {
                        "id": "t1",
                        "function": {"name": "write_file", "arguments": '{"path":"a","text":"1"}'},
                    }
                ],
            ),
            _reply("Finished on last allowed call."),
        ]
    )
    res_exact = ReActAdapter(ReActConfig(max_model_calls=2)).solve(
        _task(max_model_calls=2), _TrialCtx(sandbox, llm_exact)
    )
    assert res_exact.stop_reason == "final_answer"
    assert res_exact.usage.model_calls == 2

    # Extra call refused: 2nd call still requests a tool -> stops at max_model_calls.
    llm_over = FakeLLM(
        [
            _reply(
                None,
                tool_calls=[
                    {
                        "id": "t1",
                        "function": {"name": "write_file", "arguments": '{"path":"a","text":"1"}'},
                    }
                ],
            ),
            _reply(
                None,
                tool_calls=[
                    {"id": "t2", "function": {"name": "read_file", "arguments": '{"path":"a"}'}}
                ],
            ),
            _reply("Should never be called."),
        ]
    )
    res_over = ReActAdapter(ReActConfig(max_model_calls=2)).solve(
        _task(max_model_calls=2), _TrialCtx(sandbox, llm_over)
    )
    assert res_over.stop_reason == "max_model_calls"
    assert res_over.usage.model_calls == 2
    assert len(llm_over.calls) == 2


def test_react_call_budget_notice_disabled_by_default() -> None:
    sandbox = InMemorySandbox()
    events: list[Event] = []
    llm = FakeLLM(
        [
            _reply(
                None,
                tool_calls=[
                    {
                        "id": "t1",
                        "function": {"name": "write_file", "arguments": '{"path":"a","text":"1"}'},
                    }
                ],
            ),
            _reply("Done."),
        ]
    )
    ReActAdapter(on_event=events.append).solve(
        _task(max_model_calls=3), _TrialCtx(sandbox, llm)
    )
    assert "model calls total" not in llm.calls[0]["messages"][0]["content"]
    assert not any(e.kind == "budget_notice" for e in events)
    assert not any(
        m["role"] == "user" and "Call budget:" in str(m.get("content", ""))
        for m in llm.calls[1]["messages"]
    )


def test_react_call_budget_notice_reports_remaining_and_final_call() -> None:
    sandbox = InMemorySandbox()
    events: list[Event] = []
    llm = FakeLLM(
        [
            _reply(
                None,
                tool_calls=[
                    {
                        "id": "t1",
                        "function": {"name": "write_file", "arguments": '{"path":"a","text":"1"}'},
                    }
                ],
            ),
            _reply(
                None,
                tool_calls=[
                    {"id": "t2", "function": {"name": "read_file", "arguments": '{"path":"a"}'}}
                ],
            ),
            _reply("Finishing on final allowed call."),
        ]
    )
    result = ReActAdapter(call_budget_notice=True, on_event=events.append).solve(
        _task(max_model_calls=3), _TrialCtx(sandbox, llm)
    )
    assert result.stop_reason == "final_answer"
    assert result.usage.model_calls == 3

    # Call 1 states the total budget in the system prompt with no redundant user notice.
    call1_msgs = llm.calls[0]["messages"]
    assert "at most 3 model calls total" in call1_msgs[0]["content"]
    assert len(call1_msgs) == 2

    # Call 2 reports 2 of 3 remaining.
    call2_notices = [
        m["content"]
        for m in llm.calls[1]["messages"]
        if m["role"] == "user" and "Call budget:" in str(m.get("content", ""))
    ]
    assert call2_notices == ["Call budget: 2 of 3 model calls remaining."]

    # Call 3 warns that 1 final call remains and tool calls must stop.
    call3_notices = [
        m["content"]
        for m in llm.calls[2]["messages"]
        if m["role"] == "user" and "Call budget:" in str(m.get("content", ""))
    ]
    assert len(call3_notices) == 2
    assert "1 model call remaining (your final call)" in call3_notices[-1]
    assert "Do not call tools" in call3_notices[-1]

    budget_events = [e for e in events if e.kind == "budget_notice"]
    assert len(budget_events) == 2


def test_react_call_budget_notice_singular_grammar_for_one_call() -> None:
    sandbox = InMemorySandbox()
    events: list[Event] = []
    llm = FakeLLM([_reply("Single call answer.")])
    result = ReActAdapter(call_budget_notice=True, on_event=events.append).solve(
        _task(max_model_calls=1), _TrialCtx(sandbox, llm)
    )
    assert result.stop_reason == "final_answer"
    assert "at most 1 model call total" in llm.calls[0]["messages"][0]["content"]
    assert not any(e.kind == "budget_notice" for e in events)
