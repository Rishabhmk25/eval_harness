"""Docker integration tests for sandbox lifecycle and isolation."""

from __future__ import annotations

import json
import subprocess
import sys
import time
import uuid
from pathlib import Path

import pytest

from harness.sandbox import (
    HARNESS_LABEL_PREFIX,
    ContainerConfig,
    ContainerSandbox,
    ResourceLabels,
)


@pytest.mark.docker
def test_container_lifecycle_labels_and_exception_cleanup() -> None:
    run_id = f"t11a-{uuid.uuid4().hex[:8]}"
    labels = ResourceLabels(
        run_id=run_id,
        role="agent",
        arm_id="react",
        task_key="practice/is_palindrome",
        repeat=0,
        attempt_number=1,
    )
    config = ContainerConfig(
        image="eval-harness-react:base",
        labels=labels,
        name=f"eval-harness-{run_id}",
    )
    container_id: str | None = None

    with pytest.raises(RuntimeError, match="trigger cleanup"):
        with ContainerSandbox(config) as sb:
            container_id = sb.container_id
            assert container_id is not None

            # Verify exec runs as a separate process (not PID 1).
            pid_proc = sb.exec(["python", "-c", "import os; print(os.getpid())"], timeout_s=10.0)
            assert pid_proc.returncode == 0
            assert int(pid_proc.stdout.decode("utf-8").strip()) != 1

            # Verify ownership labels are present on the container.
            inspect = subprocess.run(
                ["docker", "inspect", container_id],
                capture_output=True,
                text=True,
                timeout=30,
                check=True,
            )
            info = json.loads(inspect.stdout)[0]
            actual_labels = info["Config"]["Labels"]
            for key, value in labels.to_dict().items():
                assert actual_labels.get(key) == value
            assert (
                actual_labels[f"{HARNESS_LABEL_PREFIX}.attempt_key"]
                == f"{run_id}/react/practice/is_palindrome/0/attempt-1"
            )

            raise RuntimeError("trigger cleanup")

    assert container_id is not None
    check = subprocess.run(
        ["docker", "ps", "-aq", "--filter", f"id={container_id}"],
        capture_output=True,
        text=True,
        timeout=30,
        check=True,
    )
    assert check.stdout.strip() == ""


@pytest.mark.docker
@pytest.mark.parametrize(
    ("role", "image", "memory_mib", "pids", "mounts"),
    [
        ("agent", "react", 2048, 256, {"/workspace": 256, "/tmp": 64}),
        ("grader", "grader", 1024, 128, {"/workspace": 256, "/tmp": 64, "/reports": 16}),
        # Exercise the offline resource profile using an existing Python image.
        ("gateway", "react", 512, 128, {"/tmp": 32}),
    ],
)
def test_offline_isolation(
    role: str, image: str, memory_mib: int, pids: int, mounts: dict[str, int]
) -> None:
    config = ContainerConfig(
        image=f"eval-harness-{image}:base",
        labels=ResourceLabels(run_id=f"t11b-{uuid.uuid4().hex}", role=role),
    )
    memory_bytes = memory_mib * 1024**2
    with ContainerSandbox(config) as sb:
        assert sb.container_id is not None
        inspect = sb.client.run(["inspect", sb.container_id], timeout_s=config.control_timeout_s)
        inspect.check_returncode()
        info = json.loads(inspect.stdout)[0]
        host = info["HostConfig"]
        assert host["NanoCpus"] == 1_000_000_000
        assert host["Memory"] == host["MemorySwap"] == memory_bytes
        assert host["PidsLimit"] == pids
        assert info["Config"]["User"] == "1000:1000"
        assert host["ReadonlyRootfs"] and not host["Privileged"]
        assert host["CapDrop"] == ["ALL"] and not host["CapAdd"]
        assert "no-new-privileges" in host["SecurityOpt"]
        assert host["NetworkMode"] == "none"
        assert not host["Binds"] and not host["VolumesFrom"] and not host["Devices"]
        assert all(m["Type"] == "tmpfs" for m in info["Mounts"])
        assert set(host["Tmpfs"]) == set(mounts)

        # Check the kernel's view too. Docker settings alone cannot establish
        # that the cgroup v2 controllers or mount options took effect.
        probe = sb.exec(
            [
                "python",
                "-I",
                "-c",
                _ISOLATION_PROBE,
                str(memory_bytes),
                str(pids),
                json.dumps(mounts),
            ],
            timeout_s=10,
        )
        assert probe.returncode == 0, probe.stderr.decode(errors="replace")


_ISOLATION_PROBE = """
import json
import os
import sys
from pathlib import Path

memory, pids, mounts = sys.argv[1:]
cgroup = Path("/sys/fs/cgroup")
quota, period = (cgroup / "cpu.max").read_text().split()
assert int(quota) == int(period) > 0, (quota, period)
for name, expected in (("memory.max", memory), ("memory.swap.max", "0"), ("pids.max", pids)):
    actual = (cgroup / name).read_text().strip()
    assert actual == expected, (name, actual, expected)

assert os.geteuid() == os.getegid() == 1000
status = dict(line.split(":", 1) for line in Path("/proc/self/status").read_text().splitlines())
for name in ("CapInh", "CapPrm", "CapEff", "CapBnd", "CapAmb"):
    assert int(status[name], 16) == 0, (name, status[name])
assert status["NoNewPrivs"].strip() == "1"
assert os.listdir("/sys/class/net") == ["lo"]
assert not Path("/var/run/docker.sock").exists()
assert os.statvfs("/").f_flag & os.ST_RDONLY

entries = Path("/proc/mounts").read_text().splitlines()
filesystems = {line.split()[1]: line.split()[2] for line in entries}
for path, mib in json.loads(mounts).items():
    assert filesystems[path] == "tmpfs", path
    fs = os.statvfs(path)
    assert fs.f_blocks * fs.f_frsize == mib * 1024**2, path
    assert fs.f_flag & os.ST_NODEV and fs.f_flag & os.ST_NOSUID, path
    test = Path(path) / "write-check"
    test.write_bytes(b"ok")
    assert test.read_bytes() == b"ok"
"""


@pytest.mark.docker
@pytest.mark.parametrize(("role", "image"), [("agent", "react"), ("grader", "grader")])
def test_workspace_transfers(role: str, image: str) -> None:
    from harness.sandbox import DockerError

    config = ContainerConfig(
        image=f"eval-harness-{image}:base",
        labels=ResourceLabels(run_id=f"transfer-{uuid.uuid4().hex}", role=role),
    )
    with ContainerSandbox(config) as sb:
        payload = bytes(range(256)) * 4096
        path = "nested/file with $ spaces.bin"
        sb.stage_files({path: payload, "empty": b"", "large": payload + b"x"})
        timestamps = sb.exec(["stat", "-c", "%Y", ".", "nested", path], timeout_s=5)
        assert timestamps.stdout.splitlines() == [b"0", b"0", b"0"]
        assert sb.read_bytes(path) == payload
        assert sb.read_bytes("empty") == b""
        with pytest.raises(DockerError, match="too large"):
            sb.read_bytes("large")
        sb.write_bytes(path, payload[::-1])
        assert sb.read_bytes(path) == payload[::-1]
        sb.write_file(path, "π\r\n")
        assert sb.read_file(path) == "π\r\n"
        with pytest.raises(ValueError, match="limit"):
            sb.write_file(path, "π" * 524289)
        assert sb.read_file(path) == "π\r\n"

        setup = sb.exec(
            [
                "python",
                "-I",
                "-c",
                """
import os
assert os.getuid() == 1000
assert not os.access("/opt/harness/transfer.py", os.W_OK)
os.symlink("/tmp", "link")
os.symlink("empty", "leaf")
os.mkfifo("pipe")
os.link("empty", "alias")
""",
            ],
            timeout_s=5,
        )
        assert setup.returncode == 0, setup.stderr
        for unsafe in ("link/out", "leaf", "pipe", "alias", "nested"):
            with pytest.raises(DockerError):
                sb.read_file(unsafe)
            with pytest.raises(DockerError):
                sb.write_file(unsafe, "blocked")
        assert sb.exec(["test", "!", "-e", "/tmp/out"], timeout_s=5).returncode == 0
        assert sb.exec(["test", "!", "-s", "empty"], timeout_s=5).returncode == 0


@pytest.mark.docker
@pytest.mark.parametrize(("role", "image"), [("agent", "react"), ("grader", "grader")])
def test_one_second_deadline_reaps_detached_writer(role: str, image: str) -> None:
    config = ContainerConfig(
        image=f"eval-harness-{image}:base",
        labels=ResourceLabels(run_id=f"deadline-{uuid.uuid4().hex}", role=role),
    )
    program = """
import os
import signal
import time
from pathlib import Path

print(os.getpid(), flush=True)
if os.fork() == 0:
    print(os.getpid(), flush=True)
    if os.fork() == 0:
        os.setsid()
        signal.signal(signal.SIGTERM, signal.SIG_IGN)
        Path("partial").write_text("started")
        print(os.getpid(), flush=True)
        time.sleep(2)
        Path("partial").write_text("survived")
time.sleep(30)
"""
    with ContainerSandbox(config) as sb:
        started = time.monotonic()
        result = sb.exec(["python", "-c", program], timeout_s=1)
        assert 1 <= time.monotonic() - started < 1 + config.cleanup_grace_s
        assert result.returncode == 124 and result.timed_out, result.stderr
        pids = result.stdout.decode().splitlines()
        assert len(set(pids)) == 3
        check = sb.exec(
            [
                "python",
                "-c",
                "import os, sys\nfor pid in sys.argv[1:]:\n"
                "    assert not os.path.exists('/proc/' + pid), pid",
                *pids,
            ],
            timeout_s=3,
        )
        assert check.returncode == 0, check.stderr
        assert sb.read_file("partial") == "started"


@pytest.mark.docker
def test_normal_exit_preserves_status_and_reaps_background_child() -> None:
    config = ContainerConfig(
        image="eval-harness-react:base",
        labels=ResourceLabels(run_id=f"deadline-{uuid.uuid4().hex}", role="agent"),
    )
    with ContainerSandbox(config) as sb:
        result = sb.exec(
            ["sh", "-c", "sleep 30 & echo $!; printf diagnostic >&2; exit 124"],
            timeout_s=3,
        )
        assert result.returncode == 124 and not result.timed_out
        assert result.stderr == b"diagnostic"
        pid = int(result.stdout)
        assert sb.exec(["test", "!", "-e", f"/proc/{pid}"], timeout_s=3).returncode == 0


@pytest.mark.docker
def test_bounded_output_flood_completes_without_blocking() -> None:
    config = ContainerConfig(
        image="eval-harness-react:base",
        labels=ResourceLabels(run_id=f"flood-{uuid.uuid4().hex[:8]}", role="agent"),
    )
    program = (
        "import sys\n"
        "out = b'O' * 65536\n"
        "err = b'E' * 65536\n"
        "for _ in range(32):\n"
        "    sys.stdout.buffer.write(out)\n"
        "    sys.stderr.buffer.write(err)\n"
        "sys.stdout.buffer.flush()\n"
        "sys.stderr.buffer.flush()\n"
    )
    with ContainerSandbox(config) as sb:
        res = sb.run(["python", "-c", program], timeout_s=15.0)
    assert res.exit_code == 0
    assert res.timed_out is False
    assert len(res.stdout) == 4000
    assert len(res.stderr) == 4000
    assert res.stdout_truncated is True
    assert res.stderr_truncated is True
    assert res.stdout_bytes == 32 * 65536
    assert res.stderr_bytes == 32 * 65536


@pytest.mark.docker
def test_sandbox_module_self_check() -> None:
    repo_root = Path(__file__).resolve().parents[2]
    proc = subprocess.run(
        [sys.executable, "-m", "harness.sandbox"],
        cwd=repo_root,
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
    )
    assert proc.returncode == 0, f"stdout:\n{proc.stdout}\nstderr:\n{proc.stderr}"
    assert "egress blocked" in proc.stdout
