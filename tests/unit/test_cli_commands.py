"""Unit tests for T2.6 CLI subcommands and exit codes."""

from __future__ import annotations

from pathlib import Path

from harness.cli import main


def test_cli_plan_succeeds(capsys: object) -> None:
    code = main(["plan", "experiments/smoke.yaml"])
    assert code == 0


def test_cli_plan_invalid_file_exits_nonzero() -> None:
    assert main(["plan", "experiments/does_not_exist.yaml"]) == 1


def test_cli_replay_without_offline_exits_nonzero(tmp_path: Path) -> None:
    assert main(["replay", "missing-run", "--runs-dir", str(tmp_path)]) == 2


def test_cli_resume_missing_run_exits_nonzero(tmp_path: Path) -> None:
    assert main(["resume", "missing-run", "--runs-dir", str(tmp_path)]) == 1


def test_cli_report_missing_run_exits_nonzero(tmp_path: Path) -> None:
    assert main(["report", "missing-run", "--runs-dir", str(tmp_path)]) == 1


def test_cli_diff_invalid_selector_exits_nonzero(tmp_path: Path) -> None:
    assert main(["diff", "bad-selector", "also-bad", "--runs-dir", str(tmp_path)]) == 1
