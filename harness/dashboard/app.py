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


def render_app(
    bundle_path: Path = Path("fixtures/demo/bundle.json"),
    output: Path = Path("analytics/demo.html"),
) -> Path:
    """Produce a portable, read-only page from the reviewed results and synthetic examples."""
    from scripts.verify_results import DEFAULT_BUNDLE, verify_bundle

    demo = load_bundle(bundle_path)
    if demo.get("synthetic") is not True:
        raise ValueError("Expected synthetic examples")
    data = {
        "scores": verify_bundle(),
        "trials": json.loads((DEFAULT_BUNDLE / "trials.json").read_text()),
        "excerpt": load_bundle(DEFAULT_BUNDLE / "trace.json"),
        "examples": demo["examples"],
    }
    encoded = json.dumps(data, allow_nan=False).replace("<", "\\u003c")
    template = Path(__file__).with_name("viewer.html").read_text()
    output.parent.mkdir(exist_ok=True, parents=True)
    output.write_text(template.replace("__BUNDLE__", encoded), encoding="utf-8")
    return output


if __name__ == "__main__":
    print("Open", render_app().resolve())
