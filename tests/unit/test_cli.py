"""Unit tests for the harness CLI and host test discovery."""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

import pytest


def test_cli_help_via_module() -> None:
    result = subprocess.run(
        [sys.executable, "-m", "harness.cli", "--help"],
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 0
    assert "usage: harness" in result.stdout
    assert "evaluation harness" in result.stdout


def test_cli_help_via_entrypoint() -> None:
    entrypoint = Path(sys.executable).parent / "harness"
    result = subprocess.run(
        [str(entrypoint), "--help"],
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 0
    assert "usage: harness" in result.stdout


def test_cli_version() -> None:
    result = subprocess.run(
        [sys.executable, "-m", "harness.cli", "--version"],
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 0
    assert "harness 0.1.0" in result.stdout


def test_host_test_discovery_scopes_to_tests(tmp_path: Path) -> None:
    """Default pytest discovery must only collect tests under tests/."""
    pyproject = tmp_path / "pyproject.toml"
    pyproject.write_text(
        '[tool.pytest.ini_options]\ntestpaths = ["tests"]\n'
        'markers = ["docker: requires Docker integration"]\n',
        encoding="utf-8",
    )
    for rel in (
        "tests/unit/test_ok.py",
        "tasks/practice/sample/hidden/test_hidden.py",
        "docker/grader/test_image.py",
    ):
        path = tmp_path / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("def test_placeholder():\n    assert True\n", encoding="utf-8")

    result = subprocess.run(
        [sys.executable, "-m", "pytest", "--collect-only", "-q"],
        cwd=tmp_path,
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 0
    collected = [
        line.strip()
        for line in result.stdout.splitlines()
        if line.strip().endswith("test_placeholder")
    ]
    assert collected == ["tests/unit/test_ok.py::test_placeholder"]


def test_unknown_flag_exits_nonzero() -> None:
    with pytest.raises(SystemExit) as exc_info:
        from harness.cli import main

        main(["--does-not-exist"])
    assert exc_info.value.code == 2
