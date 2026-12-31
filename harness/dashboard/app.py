"""Read-only offline dashboard consuming JSON bundles directly (T8.2, no DuckDB)."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any


def load_bundle(bundle_path: Path) -> dict[str, Any]:
    """Load a sanitized JSON viewer bundle using the standard library only."""
    data = json.loads(bundle_path.read_text(encoding="utf-8"))
    if not isinstance(data, dict):
        raise ValueError("Viewer bundle must be a JSON object")
    return data


def build_overview(bundle: dict[str, Any]) -> dict[str, Any]:
    """Extract overview metrics directly matching the summary."""
    summary = bundle.get("summary", {})
    return {
        "bundle_label": bundle.get("label", "unknown"),
        "synthetic": bool(bundle.get("synthetic", False)),
        "arms": list(summary.get("arms", [])),
        "comparison": summary.get("comparison"),
        "example_count": len(bundle.get("examples", [])),
    }


def render_app(bundle_path: Path = Path("fixtures/demo/bundle.json")) -> None:
    """Render the Streamlit read-only viewer when Streamlit is installed."""
    import streamlit as st  # type: ignore[import-not-found]

    bundle = load_bundle(bundle_path)
    overview = build_overview(bundle)
    st.set_page_config(page_title="Agent Eval Harness · Offline Viewer", layout="wide")
    st.title("Agent Eval Harness · Offline Viewer")
    if overview["synthetic"]:
        st.warning("Synthetic demo bundle — no live provider data or credentials.")
    st.json(overview)

    st.subheader("Example traces")
    for example in bundle.get("examples", []):
        with st.expander(f"{example['label']} ({example['outcome']})"):
            if example.get("telemetry_status") != "complete":
                st.info(f"Telemetry status: {example.get('telemetry_status', 'unavailable')}")
            st.json(example)


if __name__ == "__main__":
    render_app()
