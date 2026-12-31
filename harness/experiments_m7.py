"""Controlled experiments helpers: budget sweep, loop reminder, diff, trade-offs (M7)."""

from __future__ import annotations

import hashlib
import json
from dataclasses import asdict, dataclass, replace
from typing import Any

from harness.planner import PlannedArm
from harness.types import Limits


def generate_budget_sweep(
    base_arm: PlannedArm,
    token_caps: list[int],
    *,
    arm_prefix: str | None = None,
) -> tuple[PlannedArm, ...]:
    """Generate arms varying ONLY ``max_tokens``. Rejects empty or non-positive caps."""
    if not token_caps:
        raise ValueError("token_caps must be non-empty")
    prefix = arm_prefix or base_arm.id
    arms: list[PlannedArm] = []
    seen: set[int] = set()
    for cap in token_caps:
        if type(cap) is not int or cap <= 0:
            raise ValueError(f"Token cap must be a positive integer, got {cap!r}")
        if cap in seen:
            raise ValueError(f"Duplicate token cap: {cap}")
        seen.add(cap)
        new_limits = replace(base_arm.limits, max_tokens=cap)
        # Assert only max_tokens changed.
        if (
            new_limits.max_model_calls != base_arm.limits.max_model_calls
            or new_limits.active_timeout_s != base_arm.limits.active_timeout_s
            or new_limits.hard_timeout_s != base_arm.limits.hard_timeout_s
            or new_limits.grade_timeout_s != base_arm.limits.grade_timeout_s
        ):
            raise AssertionError("Budget sweep must change only max_tokens")
        arms.append(replace(base_arm, id=f"{prefix}_{cap}", limits=new_limits))
    return tuple(arms)


def assert_only_token_cap_changed(a: Limits, b: Limits) -> None:
    """Reject accidental changes to any limit field other than ``max_tokens``."""
    for field_name in ("max_model_calls", "active_timeout_s", "hard_timeout_s", "grade_timeout_s"):
        if getattr(a, field_name) != getattr(b, field_name):
            raise ValueError(f"Accidental change to {field_name} in budget sweep")


class LoopReminderController:
    """Detects 3 identical consecutive tool requests with no edit/new result and fires once."""

    REMINDER_TEXT = (
        "Reminder: you repeated the same tool call three times without new results or edits. "
        "Change strategy before calling another tool."
    )

    def __init__(self, *, enabled: bool = True, threshold: int = 3) -> None:
        self.enabled = enabled
        self.threshold = threshold
        self._last_key: tuple[str, str, str] | None = None
        self._streak = 0
        self.reminder_sent = False
        self.trigger_count = 0

    def observe(
        self,
        *,
        tool_name: str,
        arguments: Any,
        result_digest: str,
        workspace_changed: bool = False,
    ) -> str | None:
        """Return a concise reminder string at most once per trial, else ``None``."""
        if workspace_changed:
            self._last_key = None
            self._streak = 0
            return None
        arg_hash = hashlib.sha256(
            json.dumps(arguments, sort_keys=True, separators=(",", ":"), default=str).encode(
                "utf-8"
            )
        ).hexdigest()
        key = (tool_name, arg_hash, result_digest)
        if key == self._last_key:
            self._streak += 1
        else:
            self._last_key = key
            self._streak = 1

        if self.enabled and not self.reminder_sent and self._streak >= self.threshold:
            self.reminder_sent = True
            self.trigger_count += 1
            return self.REMINDER_TEXT
        return None


def compare_manifests(left: dict[str, Any], right: dict[str, Any]) -> dict[str, tuple[Any, Any]]:
    """Return every top-level key whose value differs between two frozen manifests."""
    diffs: dict[str, tuple[Any, Any]] = {}
    for key in sorted(left.keys() | right.keys()):
        if key in ("run_id", "config_hash"):
            continue
        lv, rv = left.get(key), right.get(key)
        if lv != rv:
            diffs[key] = (lv, rv)
    return diffs


@dataclass(frozen=True)
class ArmTradeoff:
    arm_id: str
    pass_rate: float
    mean_tokens: float
    mean_active_s: float
    dominated: bool = False
    dominated_by: tuple[str, ...] = ()
    interval: tuple[float, float] | None = None

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


def analyze_tradeoffs(arms: list[ArmTradeoff]) -> list[ArmTradeoff]:
    """Mark an arm dominated if another has >= success at <= cost with one strict win."""
    out: list[ArmTradeoff] = []
    for candidate in arms:
        dominators: list[str] = []
        for other in arms:
            if other.arm_id == candidate.arm_id:
                continue
            ge_success = other.pass_rate >= candidate.pass_rate
            le_tokens = other.mean_tokens <= candidate.mean_tokens
            le_time = other.mean_active_s <= candidate.mean_active_s
            strict = (
                other.pass_rate > candidate.pass_rate
                or other.mean_tokens < candidate.mean_tokens
                or other.mean_active_s < candidate.mean_active_s
            )
            if ge_success and le_tokens and le_time and strict:
                dominators.append(other.arm_id)
        out.append(
            replace(
                candidate,
                dominated=bool(dominators),
                dominated_by=tuple(sorted(dominators)),
            )
        )
    return out
