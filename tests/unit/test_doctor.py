"""Unit tests for T4.4 offline doctor, live probe ceilings, and pilot plan."""

from __future__ import annotations

import subprocess
from pathlib import Path

import pytest

from harness.doctor import (
    PROBE_MAX_REQUESTS,
    PROBE_MAX_TOKENS,
    run_live_probe,
    run_offline_doctor,
)
from harness.llm import FakeLLM
from harness.planner import plan_experiment
from harness.runner import HostCapacity
from harness.types import CallEvidence, Reply, Usage


def test_offline_doctor_reports_uncertain_ownership_without_deletion() -> None:
    calls: list[list[str]] = []

    def runner(argv: list[str]) -> subprocess.CompletedProcess[str]:
        calls.append(argv)
        if argv[:2] == ["docker", "info"]:
            return subprocess.CompletedProcess(argv, 0, "29.10.2\n", "")
        if argv[:3] == ["docker", "image", "inspect"]:
            return subprocess.CompletedProcess(argv, 0, "[]", "")
        if argv[:2] == ["docker", "ps"]:
            return subprocess.CompletedProcess(argv, 0, "stale123\t\n", "")
        if argv[:3] == ["docker", "network", "ls"]:
            return subprocess.CompletedProcess(argv, 0, "net456\trun-old\n", "")
        return subprocess.CompletedProcess(argv, 0, "", "")

    report = run_offline_doctor(
        command_runner=runner,
        capacity_probe=lambda _p: HostCapacity(16_384, 8, 50_000),
    )
    assert report.ok is True
    assert report.stale_resources.uncertain_ids == ("stale123",)
    assert report.stale_resources.network_ids == ("net456",)
    assert any("not deleted" in w for w in report.warnings)
    # Never issues docker rm or prune.
    assert not any("rm" in cmd or "prune" in cmd for cmd in calls)


def test_live_probe_enforces_flag_identity_tools_usage_and_ceilings() -> None:
    with pytest.raises(ValueError, match="--live"):
        run_live_probe(FakeLLM([]), requested_model="m1", live=False)

    with pytest.raises(ValueError, match="max_requests"):
        run_live_probe(
            FakeLLM([]),
            requested_model="m1",
            live=True,
            max_requests=PROBE_MAX_REQUESTS + 1,
        )

    # Excess token reservation denied before contacting LLM.
    res_over = run_live_probe(
        FakeLLM([]),
        requested_model="m1",
        live=True,
        estimated_input_tokens=PROBE_MAX_TOKENS,
        max_output_tokens=1,
    )
    assert res_over.ok is False
    assert res_over.requests_sent == 0

    # Identity mismatch detected.
    bad_id = Reply(
        message={"role": "assistant", "tool_calls": [{"id": "1"}]},
        usage=Usage(prompt_tokens=10, completion_tokens=5, model_calls=1),
        evidence=CallEvidence("a", "c", 1, "m1", returned_model="wrong-model"),
    )
    res_mismatch = run_live_probe(FakeLLM([bad_id]), requested_model="m1", live=True)
    assert res_mismatch.ok is False
    assert res_mismatch.drift_status == "model_mismatch"

    # Missing tool_calls detected.
    no_tools = Reply(
        message={"role": "assistant", "content": "no tool"},
        usage=Usage(prompt_tokens=10, completion_tokens=5, model_calls=1),
        evidence=CallEvidence("a", "c", 1, "m1", returned_model="m1"),
    )
    assert run_live_probe(FakeLLM([no_tools]), requested_model="m1", live=True).ok is False

    # Valid probe passes.
    good = Reply(
        message={"role": "assistant", "tool_calls": [{"id": "tc-1"}]},
        usage=Usage(prompt_tokens=20, completion_tokens=10, model_calls=1),
        evidence=CallEvidence("a", "c", 1, "m1", returned_model="m1", revision="rev-1"),
    )
    ok_res = run_live_probe(FakeLLM([good]), requested_model="m1", live=True)
    assert ok_res.ok is True
    assert ok_res.tokens_used == 30


def test_pilot_yaml_parses_with_expected_ceilings() -> None:
    manifest = plan_experiment(Path("experiments/pilot.yaml"))
    assert manifest.mode == "live"
    assert len(manifest.trials) == 2
    assert manifest.policy.concurrency == 1
    assert manifest.policy.max_attempts == 1
    assert manifest.policy.max_upstream_requests == 20
    assert manifest.policy.max_total_tokens == 60_000


def test_cli_live_probe_uses_capped_transport(tmp_path, monkeypatch, capsys):
    import json

    from harness import cli
    from harness.llm import OpenAICompatibleLLM, TransientLLMError

    root = Path.cwd()
    monkeypatch.chdir(tmp_path)
    for name in ("experiments", "config", "tasks"):
        (tmp_path / name).symlink_to(root / name)
    monkeypatch.setenv("CEREBRAS_BASE_URL", "https://test.invalid/v1")
    monkeypatch.setenv("CEREBRAS_API_KEY", "fixture")
    monkeypatch.setattr(
        "harness.doctor.run_offline_doctor",
        lambda **kw: run_offline_doctor(
            command_runner=lambda args: subprocess.CompletedProcess(args, 0, "", "")
        ),
    )
    sent = []

    def send(payload, timeout):
        sent.append(payload)
        if len(sent) == 1:
            raise TransientLLMError("lost")
        return {
            "model": payload["model"],
            "choices": [
                {
                    "message": {
                        "tool_calls": [
                            {
                                "id": "x",
                                "type": "function",
                                "function": {"name": "ping", "arguments": '{"value":"ok"}'},
                            }
                        ]
                    }
                }
            ],
            "usage": {"prompt_tokens": 3, "completion_tokens": 2},
        }

    monkeypatch.setattr(OpenAICompatibleLLM, "_build_default_transport", lambda _: send)
    command = ["doctor", "--live", "--experiment", "experiments/pilot.yaml", "--json"]
    assert cli.main(command) == 0
    result = json.loads(capsys.readouterr().out)
    assert result["probe"]["requests_sent"] == 2 and result["probe"]["unresolved_holds"] == 1
    assert [s["max_tokens"] for s in sent] == [256, 256]
    assert cli.main([*command, "--max-requests", "3"]) == 1 and len(sent) == 2
