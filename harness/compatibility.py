"""Adapter compatibility matrix and safe metric reporting (T5.4)."""

from __future__ import annotations

from dataclasses import asdict, dataclass
from typing import Any


@dataclass(frozen=True)
class AdapterCapability:
    adapter_id: str
    supported_packs: tuple[str, ...]
    tool_visibility: str  # "full" | "unavailable"
    prompt_customization: str  # "full" | "fixed"
    usage_source: str  # "gateway" | "adapter" | "unavailable"
    enforcement_mode: str  # "gateway_authoritative" | "client_estimated" | "unavailable"
    iterative_tools: bool
    notes: str = ""

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


ADAPTER_COMPATIBILITY_MATRIX: dict[str, AdapterCapability] = {
    "react": AdapterCapability(
        adapter_id="react",
        supported_packs=("practice", "coding", "multifile", "tools"),
        tool_visibility="full",
        prompt_customization="fixed",
        usage_source="gateway",
        enforcement_mode="gateway_authoritative",
        iterative_tools=True,
        notes="Host loop with Docker workspace and live inference through the gateway.",
    ),
    "direct": AdapterCapability(
        adapter_id="direct",
        supported_packs=("practice", "coding", "multifile"),
        tool_visibility="unavailable",
        prompt_customization="fixed",
        usage_source="gateway",
        enforcement_mode="gateway_authoritative",
        iterative_tools=False,
        notes="Host baseline with one gateway call in live mode and no iterative tools.",
    ),
    "mini-swe-agent": AdapterCapability(
        adapter_id="mini-swe-agent",
        supported_packs=(),
        tool_visibility="unavailable",
        prompt_customization="fixed",
        usage_source="unavailable",
        enforcement_mode="unavailable",
        iterative_tools=True,
        notes=(
            "External package is unconfigured. Tool telemetry is unavailable "
            "and must not be reported as a zero error rate."
        ),
    ),
}


def compute_tool_error_rate(
    *,
    tool_errors: int | None,
    tool_calls: int | None,
    adapter_id: str,
) -> float | str:
    """Return tool error rate, or ``'unavailable'`` when tool logs are absent."""
    cap = ADAPTER_COMPATIBILITY_MATRIX.get(adapter_id)
    if cap is None or cap.tool_visibility != "full":
        return "unavailable"
    if tool_errors is None or tool_calls is None or tool_calls <= 0:
        return "unavailable"
    return tool_errors / tool_calls
