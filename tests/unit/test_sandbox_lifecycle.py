"""Unit tests for T1.1a container lifecycle, labels, and bounded client calls."""

from __future__ import annotations

import subprocess
import sys
from collections.abc import Sequence

import pytest

from harness.sandbox import (
    DEFAULT_CONTROL_TIMEOUT_S,
    HARNESS_LABEL_PREFIX,
    ContainerConfig,
    ContainerSandbox,
    DockerError,
    DockerTimeoutError,
    ResourceLabels,
    SubprocessDockerClient,
)


class FakeDockerClient:
    def __init__(
        self,
        responses: list[subprocess.CompletedProcess[bytes] | BaseException] | None = None,
    ) -> None:
        self.calls: list[tuple[tuple[str, ...], float | None, bytes | None]] = []
        self._responses = list(responses or [])

    def run(
        self,
        argv: Sequence[str],
        *,
        timeout_s: float | None = None,
        input_bytes: bytes | None = None,
    ) -> subprocess.CompletedProcess[bytes]:
        self.calls.append((tuple(argv), timeout_s, input_bytes))
        if not self._responses:
            return subprocess.CompletedProcess(list(argv), 0, b"cid-123\n", b"")
        item = self._responses.pop(0)
        if isinstance(item, BaseException):
            raise item
        return item


def test_resource_labels_attempt_and_gateway() -> None:
    attempt_labels = ResourceLabels(
        run_id="run-1",
        role="agent",
        arm_id="react",
        task_key="practice/is_palindrome",
        repeat=0,
        attempt_number=1,
    )
    data = attempt_labels.to_dict()
    assert data[f"{HARNESS_LABEL_PREFIX}.namespace"] == "eval-harness"
    assert data[f"{HARNESS_LABEL_PREFIX}.project"] == "eval-harness"
    assert data[f"{HARNESS_LABEL_PREFIX}.run_id"] == "run-1"
    assert data[f"{HARNESS_LABEL_PREFIX}.role"] == "agent"
    assert data[f"{HARNESS_LABEL_PREFIX}.trial_key"] == "run-1/react/practice/is_palindrome/0"
    assert (
        data[f"{HARNESS_LABEL_PREFIX}.attempt_key"]
        == "run-1/react/practice/is_palindrome/0/attempt-1"
    )

    gateway_labels = ResourceLabels(run_id="run-1", role="gateway", account_alias="nvidia-main")
    gdata = gateway_labels.to_dict()
    assert gdata[f"{HARNESS_LABEL_PREFIX}.role"] == "gateway"
    assert gdata[f"{HARNESS_LABEL_PREFIX}.account_alias"] == "nvidia-main"
    assert f"{HARNESS_LABEL_PREFIX}.trial_key" not in gdata


def test_lifecycle_start_exec_stop_and_timeouts() -> None:
    client = FakeDockerClient(
        [
            subprocess.CompletedProcess([], 0, b"deadbeef\n", b""),
            subprocess.CompletedProcess([], 0, b"42\n", b""),
            subprocess.CompletedProcess([], 0, b"", b""),
        ]
    )
    config = ContainerConfig(
        image="eval-harness-react:base",
        labels=ResourceLabels(run_id="r1", role="agent"),
        cleanup_grace_s=5.0,
    )
    with ContainerSandbox(config, client=client) as sb:
        assert sb.container_id == "deadbeef"
        out = sb.exec(["echo", "42"], timeout_s=10.0)
        assert out.stdout == b"42\n"

    assert sb.container_id is None
    assert len(client.calls) == 3

    start_argv, start_timeout, _ = client.calls[0]
    assert start_argv[:3] == ("run", "--detach", "--init")
    assert start_argv[-2:] == ("sleep", "infinity")
    assert f"{HARNESS_LABEL_PREFIX}.run_id=r1" in start_argv
    assert start_timeout == DEFAULT_CONTROL_TIMEOUT_S

    exec_argv, exec_timeout, _ = client.calls[1]
    assert exec_argv == ("exec", "deadbeef", "echo", "42")
    assert exec_timeout == 15.0  # command timeout (10s) + cleanup grace (5s)

    rm_argv, rm_timeout, _ = client.calls[2]
    assert rm_argv == ("rm", "--force", "deadbeef")
    assert rm_timeout == DEFAULT_CONTROL_TIMEOUT_S


def test_exception_cleanup_preserves_original_error() -> None:
    client = FakeDockerClient(
        [
            subprocess.CompletedProcess([], 0, b"cid-exc\n", b""),
            DockerError("rm failed", returncode=1, stderr="daemon busy"),
        ]
    )
    config = ContainerConfig(
        image="eval-harness-react:base",
        labels=ResourceLabels(run_id="r2", role="agent"),
    )
    with pytest.raises(ValueError, match="boom"):
        with ContainerSandbox(config, client=client):
            raise ValueError("boom")

    assert client.calls[1][0] == ("rm", "--force", "cid-exc")


def test_stalled_client_call_raises_timeout_error() -> None:
    client = SubprocessDockerClient(docker_bin=sys.executable, default_timeout_s=0.1)
    with pytest.raises(DockerTimeoutError) as exc_info:
        client.run(["-c", "import time; time.sleep(5)"])
    assert exc_info.value.timeout_s == pytest.approx(0.1)


def test_stalled_start_cleans_up_named_container() -> None:
    client = FakeDockerClient(
        [
            DockerTimeoutError("stalled", argv=("docker", "run"), timeout_s=30.0),
            subprocess.CompletedProcess([], 0, b"", b""),
        ]
    )
    config = ContainerConfig(
        image="eval-harness-react:base",
        labels=ResourceLabels(run_id="r3", role="agent"),
        name="harness-r3-test",
    )
    with pytest.raises(DockerTimeoutError):
        with ContainerSandbox(config, client=client):
            pytest.fail("body should not execute")

    assert client.calls[1][0] == ("rm", "--force", "harness-r3-test")


def test_sandbox_module_does_not_import_types_or_tasks() -> None:
    assert "harness.types" not in sys.modules
    assert "harness.tasks" not in sys.modules
