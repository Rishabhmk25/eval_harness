"""Unit tests for T6.3.1–T6.3.2 runner-owned mock tool service and scorer."""

from __future__ import annotations

from harness.scorers.tools import MockToolService, ToolScenario, score_tool_scenario


def test_mock_tool_service_isolates_attempts() -> None:
    allowed = frozenset({"set_value", "get_value", "delete_value"})
    s1 = MockToolService({"k": "v1"}, allowed)
    s2 = MockToolService({"k": "v1"}, allowed)
    s1.invoke_tool("c1", "set_value", {"key": "k", "value": "mutated"})
    assert s1.final_state() == {"k": "mutated"}
    assert s2.final_state() == {"k": "v1"}


def test_tool_scorer_checks_state_forbidden_tools_and_conflicts() -> None:
    allowed = frozenset({"set_value", "get_value", "delete_value"})
    scenario = ToolScenario(
        expected_final_state={"a": 1, "b": 2},
        forbidden_tools=frozenset({"delete_value"}),
        expected_answer_substring="done",
    )

    # Equivalent order passes.
    svc_ok = MockToolService({}, allowed)
    svc_ok.invoke_tool("1", "set_value", {"key": "b", "value": 2})
    svc_ok.invoke_tool("2", "set_value", {"key": "a", "value": 1})
    assert (
        score_tool_scenario(
            scenario,
            events=svc_ok.events,
            actual_final_state=svc_ok.final_state(),
            final_answer="all done",
        ).correctness
        is True
    )

    # Claimed success conflicting with actual state fails.
    svc_bad = MockToolService({}, allowed)
    svc_bad.invoke_tool("1", "set_value", {"key": "a", "value": 99})
    g_bad = score_tool_scenario(
        scenario,
        events=svc_bad.events,
        actual_final_state=svc_bad.final_state(),
        final_answer="all done",
    )
    assert g_bad.correctness is False and g_bad.reason == "state_mismatch"

    # Forbidden tool effect fails even if final state matches.
    svc_forb = MockToolService({"temp": 0}, allowed)
    svc_forb.invoke_tool("1", "delete_value", {"key": "temp"})
    svc_forb.invoke_tool("2", "set_value", {"key": "a", "value": 1})
    svc_forb.invoke_tool("3", "set_value", {"key": "b", "value": 2})
    g_forb = score_tool_scenario(
        scenario,
        events=svc_forb.events,
        actual_final_state=svc_forb.final_state(),
        final_answer="all done",
    )
    assert g_forb.correctness is False and g_forb.reason == "forbidden_tool_effect"
