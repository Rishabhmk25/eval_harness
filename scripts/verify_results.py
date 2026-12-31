"""Independently recompute and verify the published B1 results bundle (T9.2)."""

from __future__ import annotations

import json
import math
import sys
from collections import defaultdict
from collections.abc import Sequence
from pathlib import Path
from statistics import fmean
from typing import Any

from harness.analysis.statistics import bootstrap

DEFAULT_BUNDLE = Path("results/B1/b1-a7ee0bc3")


class VerificationError(RuntimeError):
    """Raised when recomputed metrics diverge from the published summary."""


def _assert_close(label: str, actual: float | None, expected: float | None) -> None:
    if actual is None or expected is None:
        if actual != expected:
            raise VerificationError(f"{label}: expected {expected!r}, got {actual!r}")
        return
    if not math.isclose(actual, expected, rel_tol=1e-9, abs_tol=1e-9):
        raise VerificationError(f"{label}: expected {expected!r}, got {actual!r}")


def verify_bundle(bundle_dir: Path = DEFAULT_BUNDLE) -> dict[str, Any]:
    """Recompute trial IDs, denominators, estimates, and intervals from ``trials.json``."""
    trials_path = bundle_dir / "trials.json"
    summary_path = bundle_dir / "summary.json"
    if not trials_path.is_file() or not summary_path.is_file():
        raise VerificationError(f"Missing trials.json or summary.json in {bundle_dir}")

    trials = json.loads(trials_path.read_text(encoding="utf-8"))
    published = json.loads(summary_path.read_text(encoding="utf-8"))

    by_arm_task: dict[str, dict[str, list[float]]] = defaultdict(lambda: defaultdict(list))
    paired_by_task: dict[str, dict[int, dict[str, bool]]] = defaultdict(lambda: defaultdict(dict))
    seen_keys: set[tuple[str, str, int]] = set()
    unresolved_by_arm: dict[str, int] = defaultdict(int)
    valid_by_arm: dict[str, int] = defaultdict(int)

    for row in trials:
        arm = str(row["arm"])
        task = str(row["task"])
        repeat = int(row["repeat"])
        outcome = str(row["outcome"])
        key = (arm, task, repeat)
        if key in seen_keys:
            raise VerificationError(f"Duplicate trial key: {key}")
        seen_keys.add(key)

        if outcome == "infra_error":
            unresolved_by_arm[arm] += 1
            continue
        passed = outcome == "passed"
        valid_by_arm[arm] += 1
        by_arm_task[arm][task].append(float(passed))
        paired_by_task[task][repeat][arm] = passed

    recomputed: dict[str, Any] = {}
    for arm_id in ("react", "direct"):
        task_rates = [fmean(vals) for _, vals in sorted(by_arm_task[arm_id].items())]
        arm_rate = fmean(task_rates) if task_rates else None
        pub_arm = published[arm_id]
        if valid_by_arm[arm_id] != pub_arm["valid"]:
            raise VerificationError(
                f"{arm_id}.valid: expected {pub_arm['valid']}, got {valid_by_arm[arm_id]}"
            )
        if unresolved_by_arm[arm_id] != pub_arm["unresolved"]:
            raise VerificationError(
                f"{arm_id}.unresolved: expected {pub_arm['unresolved']}, "
                f"got {unresolved_by_arm[arm_id]}"
            )
        _assert_close(f"{arm_id}.pass_rate", arm_rate, pub_arm["pass_rate"])
        recomputed[arm_id] = {
            "valid": valid_by_arm[arm_id],
            "unresolved": unresolved_by_arm[arm_id],
            "pass_rate": arm_rate,
        }

    # Match the exact task ordering and repeat pairs used by harness.analysis.diff.compare.
    task_diffs: list[float] = []
    valid_pairs = 0
    for task in sorted(paired_by_task):
        diffs: list[float] = []
        for repeat in sorted(paired_by_task[task]):
            pair = paired_by_task[task][repeat]
            if "react" in pair and "direct" in pair:
                valid_pairs += 1
                diffs.append(100.0 * (int(pair["direct"]) - int(pair["react"])))
        if diffs:
            task_diffs.append(fmean(diffs))

    est = bootstrap(task_diffs, samples=10_000, seed=42)
    pub_diff = published["direct_minus_react"]
    if valid_pairs != pub_diff["valid_pairs"]:
        raise VerificationError(
            f"valid_pairs: expected {pub_diff['valid_pairs']}, got {valid_pairs}"
        )
    if len(task_diffs) != pub_diff["matched_tasks"]:
        raise VerificationError(
            f"matched_tasks: expected {pub_diff['matched_tasks']}, got {len(task_diffs)}"
        )
    _assert_close("difference_pp", est.mean, pub_diff["difference_pp"])
    if est.interval is None or pub_diff["interval_pp"] is None:
        if est.interval != pub_diff["interval_pp"]:
            raise VerificationError("interval_pp mismatch")
    else:
        _assert_close("interval_pp[0]", est.interval[0], pub_diff["interval_pp"][0])
        _assert_close("interval_pp[1]", est.interval[1], pub_diff["interval_pp"][1])

    recomputed["direct_minus_react"] = {
        "valid_pairs": valid_pairs,
        "matched_tasks": len(task_diffs),
        "provisional": pub_diff["provisional"],
        "difference_pp": est.mean,
        "interval_pp": list(est.interval) if est.interval is not None else None,
    }
    return recomputed


def main(argv: Sequence[str] | None = None) -> int:
    bundle = Path(argv[0]) if argv else DEFAULT_BUNDLE
    try:
        res = verify_bundle(bundle)
    except VerificationError as exc:
        print(f"VERIFICATION FAILED: {exc}", file=sys.stderr)
        return 1
    d = res["direct_minus_react"]
    print(
        f"VERIFIED {bundle}: react={res['react']['pass_rate']*100:.1f}% "
        f"direct={res['direct']['pass_rate']*100:.1f}% "
        f"direct-react={d['difference_pp']:+.2f} pp "
        f"({d['valid_pairs']} pairs, {d['matched_tasks']} tasks)"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
