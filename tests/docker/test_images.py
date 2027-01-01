"""Docker integration tests for the base agent and grader images."""

from __future__ import annotations

import shutil
import subprocess

import pytest


def _require_docker() -> str:
    docker = shutil.which("docker")
    if docker is None:
        pytest.fail("docker CLI is not installed or not on PATH")
    return docker


@pytest.mark.docker
def test_grader_image_offline_smoke() -> None:
    docker = _require_docker()
    result = subprocess.run(
        [
            docker,
            "run",
            "--rm",
            "--network",
            "none",
            "--read-only",
            "--cap-drop",
            "ALL",
            "--security-opt",
            "no-new-privileges",
            "--user",
            "1000:1000",
            "--tmpfs",
            "/workspace:rw,nosuid,nodev,size=256m,uid=1000,gid=1000,mode=0700",
            "--tmpfs",
            "/tmp:rw,nosuid,nodev,size=64m,uid=1000,gid=1000,mode=1777",
            "--tmpfs",
            "/reports:rw,nosuid,nodev,size=16m,uid=1000,gid=1000,mode=0700",
            "-w",
            "/workspace",
            "eval-harness-grader:base",
            "sh",
            "-c",
            (
                "PYTEST_DISABLE_PLUGIN_AUTOLOAD=1 python -m pytest -q "
                "-p no:cacheprovider -c /opt/grader/pytest.ini "
                "--rootdir=/opt/grader --confcutdir=/opt/grader "
                "-o junit_family=xunit2 --junitxml=/reports/smoke.xml "
                "/opt/grader/test_image.py"
            ),
        ],
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
    )
    assert result.returncode == 0, f"stdout:\n{result.stdout}\nstderr:\n{result.stderr}"
    assert "2 passed" in result.stdout


@pytest.mark.docker
def test_react_image_has_tar_and_runs_non_root() -> None:
    docker = _require_docker()
    result = subprocess.run(
        [
            docker,
            "run",
            "--rm",
            "--network",
            "none",
            "--read-only",
            "--cap-drop",
            "ALL",
            "--security-opt",
            "no-new-privileges",
            "--user",
            "1000:1000",
            "--tmpfs",
            "/workspace:rw,nosuid,nodev,size=256m,uid=1000,gid=1000,mode=0700",
            "--tmpfs",
            "/tmp:rw,nosuid,nodev,size=64m,uid=1000,gid=1000,mode=1777",
            "eval-harness-react:base",
            "sh",
            "-c",
            "test $(id -u) -ne 0 && command -v tar >/dev/null && python --version",
        ],
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
    )
    assert result.returncode == 0, f"stdout:\n{result.stdout}\nstderr:\n{result.stderr}"
    assert "Python 3.12" in result.stdout
