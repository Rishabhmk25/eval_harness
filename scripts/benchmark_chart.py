"""Render the README's B1 interval plot from the reviewed public trials."""

import argparse
import json
from pathlib import Path
from statistics import fmean

from harness.analysis.statistics import bootstrap
from scripts.verify_results import DEFAULT_BUNDLE, verify_bundle

CHART = Path("docs/b1-results.svg")


def render_chart() -> str:
    scores = verify_bundle()
    trials = json.loads((DEFAULT_BUNDLE / "trials.json").read_text())
    tasks = sorted({r["task"] for r in trials})
    rows = [
        '<svg xmlns="http://www.w3.org/2000/svg" width="920" height="358" '
        'viewBox="0 0 920 358" role="img" aria-labelledby="title desc">',
        '<title id="title">B1 coding results and 95% task bootstrap intervals</title>',
        '<desc id="desc">Dots show estimates. Horizontal lines show uncertainty. '
        "The paired interval crosses zero.</desc>",
        '<rect width="920" height="358" rx="16" fill="#112a32"/>',
        '<g font-family="DejaVu Sans, sans-serif" fill="#f5fbfa">',
    ]

    def label(x, y, text, size=16, color="#f5fbfa", weight=400, anchor="start"):
        rows.append(
            f'<text x="{x}" y="{y}" fill="{color}" font-size="{size}" '
            f'font-weight="{weight}" text-anchor="{anchor}">{text}</text>'
        )

    def axis(y, ticks, suffix):
        for i, tick in enumerate(ticks):
            x = 224 + 100 * i
            color = "#b1c6ca" if tick == 0 and suffix == "" else "#36515a"
            rows.append(f'<path d="M{x} {y}v{96 if suffix else 54}" stroke="{color}"/>')
            label(x, y - 9, f"{tick}{suffix}", 14, "#b1c6ca", anchor="middle")

    def interval(y, name, value, bounds, color, offset=0):
        lo, hi = bounds
        a, b, point = (224 + (v + offset) * 4 for v in (lo, hi, value))
        label(32, y + 6, name, 18, weight=600)
        rows.append(
            f'<path d="M{a:.2f} {y}H{b:.2f} M{a:.2f} {y - 8}v16 M{b:.2f} {y - 8}v16" '
            f'stroke="{color}" stroke-width="3" fill="none"/>'
        )
        rows.append(
            f'<circle cx="{point:.2f}" cy="{y}" r="8" fill="{color}" '
            'stroke="#112a32" stroke-width="2"/>'
        )
        estimate = f"{value:+.2f} pp" if offset else f"{value:.1f}%"
        limits = f"{lo:+.2f} to {hi:+.2f}" if offset else f"{lo:.1f}–{hi:.1f}%"
        label(651, y + 6, estimate, 17, color, 700)
        label(886, y + 6, limits, 14, "#c9dcdf", anchor="end")

    label(32, 38, "Pass rate", 22, weight=700)
    label(886, 37, "10 tasks   /   3 repeats   /   60 trials", 15, "#c9dcdf", anchor="end")
    label(651, 74, "Estimate", 14, "#b1c6ca")
    label(886, 74, "95% interval", 14, "#b1c6ca", anchor="end")
    axis(83, [0, 25, 50, 75, 100], "%")
    for i, (arm, name, color) in enumerate(
        [("react", "ReAct", "#63e1be"), ("direct", "Direct", "#91c4ff")]
    ):
        rates = [
            fmean(r["outcome"] == "passed" for r in trials if r["arm"] == arm and r["task"] == t)
            for t in tasks
        ]
        bounds = bootstrap(rates, samples=10_000, seed=42).interval
        if not bounds:
            raise ValueError("Missing bootstrap interval")
        interval(
            108 + i * 48, name, scores[arm]["pass_rate"] * 100, [n * 100 for n in bounds], color
        )
    rows.append('<path d="M32 198H888" stroke="#36515a"/>')
    label(32, 234, "Paired difference", 20, weight=700)
    label(886, 234, "Percentage points", 15, "#c9dcdf", anchor="end")
    axis(277, [-50, -25, 0, 25, 50], "")
    paired = scores["direct_minus_react"]
    interval(304, "Direct − ReAct", paired["difference_pp"], paired["interval_pp"], "#ffd38a", 50)
    return "\n".join([*rows, "</g>", "</svg>", ""])


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--check", action="store_true", help="Compare with the checked-in chart")
    args = parser.parse_args()
    svg = render_chart()
    if args.check:
        if not CHART.exists() or CHART.read_text() != svg:
            parser.error("Run python -m scripts.benchmark_chart to refresh the README chart")
    else:
        CHART.parent.mkdir(exist_ok=True)
        CHART.write_text(svg, encoding="utf-8")
