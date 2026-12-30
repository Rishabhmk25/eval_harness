"""Match planned repeats, then resample paired task differences in percentage points."""

from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass
from statistics import fmean

from harness.analysis.statistics import ArmResults, Estimate, bootstrap
from harness.recovery import History


@dataclass(frozen=True)
class Comparison:
    planned_pairs: int
    valid_pairs: int
    planned_tasks: int
    matched_tasks: int
    pair_coverage: float | None
    task_coverage: float | None
    provisional: bool
    dropped: dict[tuple[str, int], str]
    task_differences_pp: dict[str, float]
    difference_pp: Estimate


def _reason(trial: History | None) -> str:
    if trial is None:
        return "not planned"
    if not trial.attempts:
        return "pending"
    last = trial.attempts[-1]
    return (last.reason_code or last.outcome or "unresolved") if last else "interrupted"


def compare(a: ArmResults, b: ArmResults, *, min_coverage: float | None = None) -> Comparison:
    if a.split != b.split:
        raise ValueError("Different task splits")
    if not a.grader_digest or a.grader_digest != b.grader_digest:
        raise ValueError("Missing or changed grader")
    threshold = min_coverage if min_coverage is not None else max(a.min_coverage, b.min_coverage)
    if not 0 <= threshold <= 1:
        raise ValueError("Invalid coverage threshold")
    # Canonicalize renamed tasks by digest. A changed digest under the same
    # name stays in the planned denominator and is explicitly dropped.
    names: dict[str, str] = {}

    def index(arm: ArmResults) -> dict[tuple[str, int], History]:
        rows = {}
        for h in arm.trials:
            if not h.task_digest:
                raise ValueError("Missing task digest")
            key = (names.setdefault(h.task_digest, h.task_key), h.repeat)
            if key in rows:
                raise ValueError("Duplicate planned pair")
            rows[key] = h
        return rows

    left, right = index(a), index(b)
    planned = left.keys() | right.keys()
    dropped = {}
    differences: dict[str, list[float]] = defaultdict(list)
    for key in sorted(planned):
        x, y = left.get(key), right.get(key)
        if x and y and x.task_digest != y.task_digest:
            dropped[key] = "changed task digest"
            continue
        first, second = x.selected if x else None, y.selected if y else None
        if not first or not second:
            dropped[key] = ", ".join(
                f"{side}: {_reason(row)}"
                for side, row in (("A", x), ("B", y))
                if not row or not row.selected
            )
            continue
        differences[key[0]].append(
            100.0 * ((second.outcome == "passed") - (first.outcome == "passed"))
        )
    task_pp = {name: fmean(values) for name, values in differences.items()}
    valid = len(planned) - len(dropped)
    tasks = len({name for name, _ in planned})
    pair_rate = valid / len(planned) if planned else None
    task_rate = len(task_pp) / tasks if tasks else None
    provisional = pair_rate is None or task_rate is None or min(pair_rate, task_rate) < threshold
    return Comparison(
        len(planned),
        valid,
        tasks,
        len(task_pp),
        pair_rate,
        task_rate,
        provisional,
        dropped,
        task_pp,
        bootstrap(list(task_pp.values()), samples=a.bootstrap_samples, seed=a.seed),
    )
