"""Focused regression tests for confirmed CodeRabbit audit fixes on harness/."""

from __future__ import annotations

from pathlib import Path
from unittest.mock import Mock

import pytest

from harness.adapters.cli import CLIAdapter, CLILaunchSpec
from harness.adapters.external import ExternalAdapterConfig, build_external_launch_spec
from harness.events import EventLog
from harness.llm import ConfigError, load_provider_config
from harness.proxy.control import listen
from harness.proxy.server import format_chat_completion
from harness.ratelimit import RateLimiter
from harness.sandbox import ContainerConfig, ContainerSandbox, DockerError, ResourceLabels
from harness.tasks import TaskValidationError, _hash_directory
from harness.types import CallEvidence, PublicTask, Reply, Usage


def test_load_provider_config_rejects_non_finite_timeout(tmp_path: Path) -> None:
    for bad in ("nan", "inf", "-inf"):
        cfg = tmp_path / "providers.yaml"
        cfg.write_text(
            "providers:\n"
            "  p:\n"
            "    base_url: https://example.com\n"
            "    key_env: K\n"
            "    rpm: 1\n"
            f"    timeout_s: {bad}\n",
            encoding="utf-8",
        )
        with pytest.raises(ConfigError, match="positive finite"):
            load_provider_config(cfg, "p", env={"K": "secret"})


def test_cli_adapter_blocks_gateway_owned_env_overrides() -> None:
    spec = CLILaunchSpec(
        image="eval-harness-react:base",
        argv=("agent",),
        gateway_url="http://gw/v1",
        credential_env="OPENAI_API_KEY",
        output_files=("solution.py",),
        env={
            "OPENAI_BASE_URL": "http://evil",
            "OPENAI_API_KEY": "evil",
            "TASK_PROMPT": "evil",
            "CEREBRAS_API_KEY": "evil",
            "INFERWAY_API_KEY": "evil",
            "SAFE_VAR": "ok",
        },
    )
    task = PublicTask(task_key="p/t", prompt="real", output_files=("solution.py",))
    cmd = CLIAdapter(spec, scoped_token="scoped").build_command(task)
    assert "OPENAI_BASE_URL=http://gw/v1" in cmd
    assert "OPENAI_API_KEY=scoped" in cmd
    assert "TASK_PROMPT=real" in cmd
    assert "SAFE_VAR=ok" in cmd
    assert "OPENAI_BASE_URL=http://evil" not in cmd
    assert "CEREBRAS_API_KEY=evil" not in cmd
    assert "INFERWAY_API_KEY=evil" not in cmd


def test_external_adapter_blocks_reenabling_disabled_flags() -> None:
    cfg = ExternalAdapterConfig(
        name="ext", image="img", argv=("run",), gateway_url="http://gw/v1", pinned_version="1.0"
    )
    with pytest.raises(ValueError, match="disabled telemetry/streaming/fallback"):
        build_external_launch_spec(
            cfg, output_files=("solution.py",), env_overrides={"DO_NOT_TRACK": "0"}
        )


def test_proxy_format_openai_response_preserves_finish_reason() -> None:
    ev = CallEvidence(
        attempt_key="a",
        call_id="c",
        transmission_index=1,
        requested_model="m",
        returned_model="m",
        revision=None,
        fingerprint=None,
        finish_reason="length",
        response_utc="2027-01-01T00:00:00Z",
        usage_source="provider",
        reserved_tokens=None,
        settlement_status="settled",
    )
    reply = Reply(message={"role": "assistant", "content": ""}, usage=Usage(1, 10), evidence=ev)
    resp = format_chat_completion(reply, model="m")
    assert resp["choices"][0]["finish_reason"] == "length"


def test_control_listen_unlinks_socket_on_exit(tmp_path: Path) -> None:
    sock = tmp_path / "runner.sock"
    with listen(sock, lambda req: req):
        assert sock.exists()
    assert not sock.exists()


def test_hash_directory_rejects_dangling_symlink(tmp_path: Path) -> None:
    dangling = tmp_path / "hidden"
    dangling.symlink_to(tmp_path / "does_not_exist")
    with pytest.raises(TaskValidationError, match="symlink"):
        _hash_directory(dangling)


def test_cancel_before_send_releases_daily_hold_after_minute_prune() -> None:
    now = [0.0]
    settled: list[tuple[str, int | None, str | None]] = []

    class _FakeDaily:
        def check(self, tx_id: str, required: int) -> None:
            return None

        def reserve(self, reservation: object) -> None:
            return None

        def settle(self, tx_id: str, actual: int | None, quota_day: str | None) -> None:
            settled.append((tx_id, actual, quota_day))

    limiter = RateLimiter(rpm=10, tpm=1000, clock=lambda: now[0], sleep=lambda _: None)
    limiter._daily = _FakeDaily()  # type: ignore[assignment]
    res = limiter.acquire(estimated_input_tokens=100)
    now[0] = 120.0  # past minute window so reservation is pruned
    limiter.acquire(estimated_input_tokens=100)
    limiter.cancel_before_send(res)
    assert settled == [(res.id, None, res.quota_day)]


def test_sandbox_retains_pending_cleanup_target_after_rm_failure() -> None:
    client = Mock()
    client.run.side_effect = [
        Mock(returncode=1, stdout=b"", stderr=b"daemon busy"),
        Mock(returncode=0, stdout=b"", stderr=b""),
    ]
    cfg = ContainerConfig(image="img", labels=ResourceLabels(run_id="r1", role="grader"))
    sb = ContainerSandbox(cfg, client=client)
    sb.container_id = "cid-123"
    with pytest.raises(DockerError):
        sb.stop()
    assert sb.container_id is None
    sb.stop()
    assert [call.args[0] for call in client.run.call_args_list] == [
        ["rm", "--force", "cid-123"],
        ["rm", "--force", "cid-123"],
    ]


def test_event_recorder_delivers_sink_in_seq_order() -> None:
    seen: list[int] = []
    rec = EventLog(attempt_key="a", sink=lambda ev: seen.append(ev.seq))
    rec.emit(kind="setup", source="runner", summary="1")
    rec.emit(kind="solve", source="runner", summary="2")
    assert seen == [1, 2]
