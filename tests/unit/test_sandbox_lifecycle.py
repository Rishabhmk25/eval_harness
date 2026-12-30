"""Unit tests for sandbox lifecycle, isolation, labels, and bounded client calls."""

from __future__ import annotations

import subprocess
import sys
from collections.abc import Sequence

import pytest

from harness.sandbox import (
    DEFAULT_CONTROL_TIMEOUT_S,
    DEFAULT_OUTPUT_LIMIT_CHARS,
    HARNESS_LABEL_PREFIX,
    CommandResult,
    ContainerConfig,
    ContainerSandbox,
    DockerError,
    DockerTimeoutError,
    ResourceLabels,
    SubprocessDockerClient,
    _extract_exit_marker,
    _run_bounded_subprocess,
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
            subprocess.CompletedProcess([], 0, b"42\n", b"\0harness-exit:0"),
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
    assert exec_argv == (
        "exec",
        "deadbeef",
        "/usr/local/bin/python",
        "-I",
        "/opt/harness/deadline.py",
        "10.0",
        "5.0",
        "echo",
        "42",
    )
    assert exec_timeout == 15.0  # command timeout (10s) + cleanup grace (5s)

    rm_argv, rm_timeout, _ = client.calls[2]
    assert rm_argv == ("rm", "--force", "deadbeef")
    assert rm_timeout == DEFAULT_CONTROL_TIMEOUT_S


@pytest.mark.parametrize(
    "failure",
    [
        DockerTimeoutError("client stalled", timeout_s=6),
        subprocess.CompletedProcess([], 0, b"", b"missing confirmation"),
        subprocess.CompletedProcess([], 137, b"", b"\0harness-exit:0"),
    ],
)
def test_unconfirmed_cleanup_discards_workspace(
    failure: subprocess.CompletedProcess[bytes] | DockerTimeoutError,
) -> None:
    client = FakeDockerClient([subprocess.CompletedProcess([], 0, b"cid", b""), failure])
    config = ContainerConfig(
        image="test", labels=ResourceLabels(run_id="deadline", role="agent"), name="named"
    )
    with ContainerSandbox(config, client=client) as sb:
        with pytest.raises(DockerError):
            sb.exec(["sleep", "20"], timeout_s=1)
        assert sb.container_id is None
        with pytest.raises(RuntimeError, match="not running"):
            sb.read_bytes("partial")
    assert [args for args, _, _ in client.calls[2:]] == [("rm", "--force", "cid")]


def test_failed_discard_also_blocks_collection() -> None:
    client = FakeDockerClient(
        [
            subprocess.CompletedProcess([], 0, b"cid", b""),
            DockerTimeoutError("client stalled", timeout_s=6),
            DockerTimeoutError("daemon unavailable", timeout_s=30),
        ]
    )
    config = ContainerConfig(image="test", labels=ResourceLabels(run_id="deadline", role="agent"))
    with ContainerSandbox(config, client=client) as sb:
        with pytest.raises(DockerTimeoutError, match="daemon unavailable"):
            sb.exec(["sleep", "20"], timeout_s=1)
        with pytest.raises(RuntimeError, match="not running"):
            sb.read_bytes("partial")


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
    proc = subprocess.run(
        [
            sys.executable,
            "-c",
            (
                "import sys, harness.sandbox; "
                "assert 'harness.types' not in sys.modules; "
                "assert 'harness.tasks' not in sys.modules"
            ),
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc.returncode == 0, proc.stderr


@pytest.mark.parametrize(
    "args",
    [
        ("--privileged",),
        ("--network=host",),
        ("-v", "/var/run/docker.sock:/var/run/docker.sock"),
        ("--user", "0"),
        ("--memory-swap=-1",),
    ],
)
def test_rejects_run_overrides(args: tuple[str, ...]) -> None:
    with pytest.raises(ValueError, match="extra_run_args"):
        ContainerConfig(
            image="eval-harness-react:base",
            labels=ResourceLabels(run_id="r1", role="agent"),
            extra_run_args=args,
        )


def test_rejects_image_option_and_unknown_profile() -> None:
    labels = ResourceLabels(run_id="r1", role="agent")
    with pytest.raises(ValueError, match="image"):
        ContainerConfig(image="--privileged", labels=labels)
    with pytest.raises(ValueError, match="role"):
        ContainerConfig(
            image="eval-harness-react:base",
            labels=ResourceLabels(run_id="r1", role="unknown"),
        )


def test_docker_limit_warning_discards_container_before_exec() -> None:
    client = FakeDockerClient(
        [subprocess.CompletedProcess([], 0, b"cid-weak\n", b"WARNING: No swap limit support\n")]
    )
    config = ContainerConfig(
        image="eval-harness-grader:base",
        labels=ResourceLabels(run_id="r1", role="grader"),
        name="test-grader",
    )
    with pytest.raises(DockerError, match="No swap limit support"):
        with ContainerSandbox(config, client=client):
            pytest.fail("a container with discarded limits must not be used")
    assert [argv for argv, _, _ in client.calls[1:]] == [("rm", "--force", "cid-weak")]


@pytest.mark.parametrize(
    "path", ["", "/tmp/x", "../x", "a/../x", "a//x", "./x", "x/", "a\\b", "x\0"]
)
def test_invalid_workspace_paths_rejected_before_dispatch(path: str) -> None:
    client = FakeDockerClient()
    config = ContainerConfig(image="test", labels=ResourceLabels(run_id="files", role="agent"))
    sandbox = ContainerSandbox(config, client=client)
    with pytest.raises(ValueError):
        sandbox.read_file(path)
    with pytest.raises(ValueError):
        sandbox.write_file(path, "test")
    with pytest.raises(ValueError):
        sandbox.stage_files({path: b"test"})
    assert not client.calls


def test_bounded_output_default_limit_and_flood() -> None:
    assert DEFAULT_OUTPUT_LIMIT_CHARS == 4000
    flood_script = (
        "import sys\n"
        "chunk = b'A' * 65536\n"
        "err = b'B' * 65536\n"
        "for _ in range(32):\n"
        "    sys.stdout.buffer.write(chunk)\n"
        "    sys.stderr.buffer.write(err)\n"
        "sys.stdout.buffer.flush()\n"
        "sys.stderr.buffer.write(b'\\0harness-exit:0')\n"
        "sys.stderr.buffer.flush()\n"
    )
    code, out_kept, out_total, out_trunc, err_kept, err_total, err_trunc, err_tail = (
        _run_bounded_subprocess(
            [sys.executable, "-c", flood_script],
            timeout_s=10.0,
            max_chars=DEFAULT_OUTPUT_LIMIT_CHARS,
        )
    )
    assert code == 0
    assert out_trunc is True
    assert err_trunc is True
    assert out_total == 32 * 65536
    assert err_total == 32 * 65536 + len(b"\0harness-exit:0")
    assert len(out_kept) <= DEFAULT_OUTPUT_LIMIT_CHARS * 4
    assert len(err_kept) <= DEFAULT_OUTPUT_LIMIT_CHARS * 4
    _, has_marker, status = _extract_exit_marker(err_kept, err_tail, err_trunc)
    assert has_marker and status == b"0"


def test_sandbox_run_returns_bounded_command_result() -> None:
    client = FakeDockerClient(
        [
            subprocess.CompletedProcess([], 0, b"cid-out\n", b""),
            subprocess.CompletedProcess(
                [],
                0,
                b"x" * 5000,
                b"y" * 5000 + b"\0harness-exit:0",
            ),
            subprocess.CompletedProcess([], 0, b"", b""),
        ]
    )
    config = ContainerConfig(
        image="eval-harness-react:base",
        labels=ResourceLabels(run_id="out-test", role="agent"),
    )
    with ContainerSandbox(config, client=client) as sb:
        res = sb.run(["echo", "flood"], timeout_s=5.0)
    assert isinstance(res, CommandResult)
    assert res.exit_code == 0
    assert res.timed_out is False
    assert len(res.stdout) == DEFAULT_OUTPUT_LIMIT_CHARS
    assert len(res.stderr) == DEFAULT_OUTPUT_LIMIT_CHARS
    assert res.stdout_truncated is True
    assert res.stderr_truncated is True
    assert res.stdout_bytes == 5000
    assert res.stderr_bytes == 5000
