"""Unit tests for T5.1 CLI adapter, T5.2 Direct baseline, T5.3 external, T5.4, T5.5.1."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from harness.adapters.cli import (
    CLIAdapter,
    CLILaunchSpec,
    ProcessEvidence,
    classify_cli_stop_reason,
)
from harness.adapters.direct import DirectAdapter
from harness.adapters.external import ExternalAdapterConfig, build_external_launch_spec
from harness.compatibility import ADAPTER_COMPATIBILITY_MATRIX, compute_tool_error_rate
from harness.llm import FakeLLM
from harness.planner import plan_experiment
from harness.sandbox import CommandResult
from harness.types import PublicTask, Reply, Usage


class _MemSandbox:
    def __init__(self, initial: dict[str, str] | None = None, exit_code: int = 0) -> None:
        self.files = dict(initial or {})
        self.exit_code = exit_code
        self.commands: list[list[str]] = []

    def read_file(self, path: str) -> str:
        return self.files[path]

    def write_file(self, path: str, text: str) -> None:
        self.files[path] = text

    def run(self, argv: list[str], timeout_s: float) -> CommandResult:
        self.commands.append(argv)
        if self.exit_code == 0 and "solution.py" not in self.files:
            self.files["solution.py"] = "ok = True\n"
        return CommandResult(
            exit_code=self.exit_code,
            stdout="done\n",
            stderr="",
            timed_out=(self.exit_code == 124),
        )


class _Ctx:
    def __init__(self, sandbox: _MemSandbox, llm: FakeLLM) -> None:
        self.sandbox = sandbox
        self.llm = llm


def _task() -> PublicTask:
    return PublicTask(
        task_key="practice/is_palindrome",
        prompt="Implement is_palindrome.",
        output_files=("solution.py",),
    )


def test_cli_adapter_launch_contract_and_exit_137_evidence() -> None:
    spec = CLILaunchSpec(
        image="eval-harness-react:base",
        argv=("python", "-c", "pass"),
        gateway_url="http://gateway:8000/v1",
        env={"NVIDIA_API_KEY": "should-be-stripped", "CUSTOM_FLAG": "1"},
    )
    adapter = CLIAdapter(spec, scoped_token="tok-scoped")
    cmd = adapter.build_command(_task())
    assert "OPENAI_BASE_URL=http://gateway:8000/v1" in cmd
    assert "OPENAI_API_KEY=tok-scoped" in cmd
    assert "CUSTOM_FLAG=1" in cmd
    assert not any(entry.startswith("NVIDIA_API_KEY=") for entry in cmd)

    sb = _MemSandbox()
    res = adapter.solve(_task(), _Ctx(sb, FakeLLM([])))
    assert res.stop_reason == "final_answer"
    assert res.usage.source == "unavailable"
    assert sb.files["solution.py"] == "ok = True\n"

    # Same exit 137 yields distinct classifications depending on evidence.
    oom = ProcessEvidence(137, "", "", False, False, False, oom_killed=True)
    timeout = ProcessEvidence(137, "", "", False, False, True, runner_stop_signal="SIGKILL")
    unknown = ProcessEvidence(137, "", "", False, False, False)
    assert classify_cli_stop_reason(oom) == "agent_memory_limit"
    assert classify_cli_stop_reason(timeout) == "active_timeout"
    assert classify_cli_stop_reason(unknown) == "unknown_termination"


def test_direct_baseline_makes_exactly_one_call_without_tools() -> None:
    sb = _MemSandbox({"solution.py": "def f(): raise NotImplementedError\n"})
    reply = Reply(
        message={
            "role": "assistant",
            "content": json.dumps({"solution.py": "def f(): return 1\n"}),
        },
        usage=Usage(prompt_tokens=30, completion_tokens=15, model_calls=1, upstream_requests=1),
    )
    llm = FakeLLM([reply])
    adapter = DirectAdapter()
    assert adapter.capabilities["iterative_tools"] is False
    result = adapter.solve(_task(), _Ctx(sb, llm))
    assert len(llm.calls) == 1
    assert llm.calls[0]["tools"] == []
    assert result.usage.model_calls == 1
    assert result.usage.tool_calls == 0
    assert sb.files["solution.py"] == "def f(): return 1\n"


def test_direct_baseline_strips_markdown_json_fence() -> None:
    sb = _MemSandbox({"solution.py": "def f(): raise NotImplementedError\n"})
    fenced = (
        "Here is the fix:\n\n"
        "```json\n"
        + json.dumps({"solution.py": "def f(): return 42\n"})
        + "\n```\n"
    )
    reply = Reply(
        message={"role": "assistant", "content": fenced},
        usage=Usage(prompt_tokens=20, completion_tokens=10, model_calls=1, upstream_requests=1),
    )
    llm = FakeLLM([reply])
    result = DirectAdapter().solve(_task(), _Ctx(sb, llm))
    assert result.usage.model_calls == 1
    assert sb.files["solution.py"] == "def f(): return 42\n"
    assert "solution.py" in result.output_manifest


def test_external_adapter_blocks_direct_keys_and_fallbacks() -> None:
    cfg = ExternalAdapterConfig(
        name="mini-swe-agent",
        image="eval-harness-mini-swe-agent:pinned",
        argv=("mini-swe-agent", "--non-interactive"),
        gateway_url="http://gateway:8000/v1",
        pinned_version="0.0.0-scaffold",
    )
    spec = build_external_launch_spec(cfg, output_files=("solution.py",))
    assert spec.env["LITELLM_TELEMETRY"] == "false"
    assert spec.env["MSWEA_DISABLE_FALLBACK"] == "1"

    with pytest.raises(ValueError, match="forbidden"):
        build_external_launch_spec(
            cfg,
            output_files=("solution.py",),
            env_overrides={"NVIDIA_API_KEY": "secret"},
        )


def test_compatibility_matrix_missing_logs_never_return_zero_error_rate() -> None:
    assert "react" in ADAPTER_COMPATIBILITY_MATRIX
    assert "direct" in ADAPTER_COMPATIBILITY_MATRIX
    assert "mini-swe-agent" in ADAPTER_COMPATIBILITY_MATRIX
    assert (
        compute_tool_error_rate(tool_errors=0, tool_calls=10, adapter_id="direct")
        == "unavailable"
    )
    assert (
        compute_tool_error_rate(tool_errors=0, tool_calls=10, adapter_id="mini-swe-agent")
        == "unavailable"
    )
    assert (
        compute_tool_error_rate(tool_errors=None, tool_calls=10, adapter_id="react")
        == "unavailable"
    )
    assert compute_tool_error_rate(tool_errors=2, tool_calls=10, adapter_id="react") == 0.2


def test_b1_agents_yaml_freezes_60_trials_and_30_pairs() -> None:
    manifest = plan_experiment(Path("experiments/agents.yaml"))
    assert manifest.mode == "live"
    assert manifest.split == "development"
    assert len(manifest.tasks) == 10
    assert len(manifest.arms) == 2
    assert len(manifest.trials) == 60
    pairs = {(t.task_key, t.repeat) for t in manifest.trials}
    assert len(pairs) == 30
    assert manifest.policy.max_attempts == 1
    assert manifest.policy.max_upstream_requests == 750
    assert manifest.policy.max_total_tokens == 1_800_000
