"""Unit tests for T6.1 trace metrics and T6.2 outcome diagnostics."""

from __future__ import annotations

from harness.analysis.traces import ToolAction, compute_trace_metrics, diagnose_trial


def test_trace_metrics_zero_denominators_and_missing_stream() -> None:
    empty = compute_trace_metrics([])
    assert empty.invalid_tool_rate == "unavailable"
    assert empty.command_failure_rate == "unavailable"
    assert empty.recovery_rate == "unavailable"
    assert empty.time_to_first_edit_s == "no_edit"

    unseen = compute_trace_metrics([], has_tool_stream=False)
    assert unseen.invalid_tool_rate == "unavailable"
    diag = diagnose_trial(measured_outcome="passed", metrics=unseen, has_tool_stream=False)
    assert diag.telemetry_status == "unavailable"
    assert "telemetry_unavailable" in diag.flags
    assert diag.measured_outcome == "passed"


def test_useful_repeated_test_after_edit_stays_unflagged() -> None:
    actions = [
        ToolAction(
            1,
            "run_command",
            {"argv": ["pytest"]},
            ok=False,
            is_command=True,
            command_exit_code=1,
            elapsed_s=1.0,
            result_digest="f1",
        ),
        ToolAction(
            2,
            "write_file",
            {"path": "pagination.py"},
            ok=True,
            is_edit=True,
            workspace_changed=True,
            elapsed_s=2.0,
            result_digest="w1",
        ),
        ToolAction(
            3,
            "run_command",
            {"argv": ["pytest"]},
            ok=True,
            is_command=True,
            command_exit_code=0,
            elapsed_s=3.0,
            result_digest="p1",
        ),
        ToolAction(
            4,
            "run_command",
            {"argv": ["pytest"]},
            ok=True,
            is_command=True,
            command_exit_code=0,
            elapsed_s=4.0,
            result_digest="p1",
        ),
    ]
    metrics = compute_trace_metrics(
        actions,
        model_token_steps=[(1.0, 100), (2.0, 50), (3.5, 80)],
        complete_trace=True,
    )
    assert metrics.repetition_flagged is False
    assert metrics.recovery_rate == 1.0
    assert metrics.time_to_first_edit_s == 2.0
    assert metrics.tokens_before_first_edit == 150
    assert metrics.tokens_after_first_edit == 80
    diag = diagnose_trial(measured_outcome="wrong_answer", metrics=metrics)
    assert "recovered_tool_error" in diag.flags
    assert "repetition_loop" not in diag.flags


def test_genuine_loop_and_incomplete_crash_flags() -> None:
    loop_actions = [
        ToolAction(1, "read_file", {"path": "a.py"}, ok=True, result_digest="r1"),
        ToolAction(2, "read_file", {"path": "a.py"}, ok=True, result_digest="r1"),
        ToolAction(3, "read_file", {"path": "a.py"}, ok=True, result_digest="r1"),
    ]
    m = compute_trace_metrics(loop_actions, complete_trace=False)
    assert m.repetition_flagged is True
    assert m.repetition_seqs == (3,)
    diag = diagnose_trial(measured_outcome="agent_crash", metrics=m)
    assert "repetition_loop" in diag.flags
    assert "incomplete_trace" in diag.flags
    assert diag.measured_outcome == "agent_crash"
