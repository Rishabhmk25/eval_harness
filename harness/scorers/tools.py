"""Runner-owned stateful mock tool service and scorer (T6.3.1–T6.3.2)."""

from __future__ import annotations

import copy
import json
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import yaml

from harness.types import Grade


@dataclass(frozen=True)
class RecordedToolCall:
    call_id: str
    name: str
    arguments: dict[str, Any]
    result: dict[str, Any]


@dataclass
class MockToolService:
    """Fresh in-memory scenario state per attempt. Never leaks private state to agents."""

    initial_state: dict[str, Any]
    _allowed_tools: frozenset[str]
    _state: dict[str, Any] = field(init=False)
    events: list[RecordedToolCall] = field(default_factory=list)

    def __post_init__(self) -> None:
        self._state = copy.deepcopy(self.initial_state)

    def invoke_tool(self, call_id: str, name: str, arguments: dict[str, Any]) -> dict[str, Any]:
        if name not in self._allowed_tools:
            result = {"ok": False, "error": f"unknown tool {name!r}"}
        elif name == "set_value":
            key = str(arguments.get("key", ""))
            self._state[key] = arguments.get("value")
            result = {"ok": True, "key": key}
        elif name == "get_value":
            key = str(arguments.get("key", ""))
            result = {"ok": key in self._state, "value": self._state.get(key)}
        elif name == "delete_value":
            key = str(arguments.get("key", ""))
            existed = key in self._state
            self._state.pop(key, None)
            result = {"ok": existed, "deleted": existed}
        else:
            result = {"ok": False, "error": f"unhandled tool {name!r}"}
        self.events.append(RecordedToolCall(call_id, name, copy.deepcopy(arguments), result))
        return copy.deepcopy(result)

    def final_state(self) -> dict[str, Any]:
        """Trusted snapshot returned directly to the scorer (never to the agent)."""
        return copy.deepcopy(self._state)


@dataclass(frozen=True)
class ToolScenario:
    expected_final_state: dict[str, Any]
    forbidden_tools: frozenset[str] = frozenset()
    expected_answer_substring: str | None = None


def score_tool_scenario(
    scenario: ToolScenario,
    *,
    events: list[RecordedToolCall],
    actual_final_state: dict[str, Any],
    final_answer: str | None = None,
) -> Grade:
    """Score ONLY runner-recorded events and trusted final state, never agent claims."""
    forbidden_used = [e.name for e in events if e.name in scenario.forbidden_tools]
    if forbidden_used:
        return Grade(
            correctness=False,
            reason="forbidden_tool_effect",
            evidence={"forbidden_used": forbidden_used},
        )
    if actual_final_state != scenario.expected_final_state:
        return Grade(
            correctness=False,
            reason="state_mismatch",
            evidence={
                "expected": scenario.expected_final_state,
                "actual": actual_final_state,
            },
        )
    if (
        scenario.expected_answer_substring is not None
        and scenario.expected_answer_substring not in (final_answer or "")
    ):
        return Grade(
            correctness=False,
            reason="answer_mismatch",
            evidence={"expected_substring": scenario.expected_answer_substring},
        )
    return Grade(
        correctness=True,
        reason="passed",
        evidence={"tool_calls": len(events)},
    )


def canonical(value: Any) -> str:
    """JSON types matter for tool arguments, including false versus zero."""
    return json.dumps(value, sort_keys=True, allow_nan=False, separators=(",", ":"))


class ToolSession:
    """Private, single-attempt service. Only the invocation callback reaches ReAct."""

    def __init__(self, directory: Path):
        self.schemas = json.loads((directory / "starter/tools.json").read_text())
        self.spec = yaml.safe_load((directory / "hidden/scenario.yaml").read_text())
        self.allowed = frozenset(schema["function"]["name"] for schema in self.schemas)
        self.service = MockToolService(self.spec["initial"], self.allowed)
        self.ids: set[str] = set()
        self.invalid = False

    def invoke_tool(self, call_id: str, name: str, arguments: dict[str, Any]) -> dict[str, Any]:
        fields = {"key", "value"} if name == "set_value" else {"key"}
        if (
            not call_id
            or call_id in self.ids
            or name not in self.allowed
            or set(arguments) != fields
            or not isinstance(arguments.get("key"), str)
        ):
            self.invalid = True
            return {"ok": False, "error": "invalid call"}
        self.ids.add(call_id)
        return self.service.invoke_tool(call_id, name, arguments)

    def grade(self, answer: str | None) -> Grade:
        calls = [[e.name, e.arguments] for e in self.service.events]
        if self.invalid or canonical(calls) not in [canonical(c) for c in self.spec["accepted"]]:
            return Grade(False, "unexpected_calls")
        if canonical(self.service.final_state()) != canonical(self.spec["expected"]):
            return Grade(False, "state_mismatch")
        if (answer or "").strip() != self.spec["answer"]:
            return Grade(False, "answer_mismatch")
        return Grade(True, "passed", {"tool_calls": len(calls)})
