"""First-conclusive selection and equal-task-weight estimates from saved artifacts."""

from __future__ import annotations

import json
import random
from collections import Counter, defaultdict
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path
from statistics import fmean

from harness.recovery import History, read_histories
from harness.types import VALID_OUTCOMES


@dataclass(frozen=True)
class ArmResults:
    arm_id: str
    split: str
    grader_digest: str
    trials: tuple[History, ...]
    bootstrap_samples: int = 10_000
    seed: int = 42
    min_coverage: float = 0.90


def load_arm(directory: Path, arm_id: str) -> ArmResults:
    plan = json.loads((directory / "manifest.json").read_text())
    trials = tuple(h for h in read_histories(directory, plan) if h.arm_id == arm_id)
    if not trials:
        raise ValueError(f"No planned trials for {arm_id}")
    settings = plan["analysis"]
    return ArmResults(
        arm_id,
        plan["split"],
        plan["metadata"]["grader_digest"],
        trials,
        settings.get("bootstrap_samples", 10_000),
        settings.get("seed", 42),
        settings.get("min_coverage", 0.90),
    )


@dataclass(frozen=True)
class Estimate:
    mean: float | None
    interval: tuple[float, float] | None
    seed: int
    samples: int
    warnings: tuple[str, ...]
    method: str = "95% task bootstrap percentile, linear interpolation"


def percentile(ordered: Sequence[float], fraction: float) -> float:
    """Interpolate at (n - 1) * p in sorted observations."""
    if not ordered or not 0 <= fraction <= 1:
        raise ValueError("Expected sorted observations and a fraction in [0,1]")
    location = (len(ordered) - 1) * fraction
    low = int(location)
    high = min(low + 1, len(ordered) - 1)
    return ordered[low] + (ordered[high] - ordered[low]) * (location - low)


def bootstrap(values: Sequence[float], *, samples: int = 10_000, seed: int = 42) -> Estimate:
    """One input per represented task, with its repeats already combined."""
    if samples < 1:
        raise ValueError("Expected positive bootstrap sample count")
    if not values:
        return Estimate(None, None, seed, samples, ("no represented tasks",))
    warnings = []
    if len(values) < 10:
        warnings.append("small task set")
    if len(set(values)) == 1:
        warnings.append("constant task values")
    rng = random.Random(seed)
    means = sorted(fmean(rng.choices(values, k=len(values))) for _ in range(samples))
    return Estimate(
        fmean(values),
        (percentile(means, 0.025), percentile(means, 0.975)),
        seed,
        samples,
        tuple(warnings),
    )


@dataclass(frozen=True)
class ArmSummary:
    arm_id: str
    planned: int
    valid: int
    unresolved: int
    pending: int
    outcomes: dict[str, int]
    attempt_outcomes: dict[str, int]
    task_rates: dict[str, float | None]
    missing_tasks: tuple[str, ...]
    represented_tasks: int
    planned_tasks: int
    score: Estimate


def summarize(arm: ArmResults) -> ArmSummary:
    """Rates are fractions. Keep attempt counts separate from selected trial counts."""
    outcomes = Counter({key: 0 for key in sorted(VALID_OUTCOMES)})
    attempts = outcomes.copy()
    attempts["interrupted"] = 0
    by_task: dict[str, list[float]] = defaultdict(list)
    unresolved = pending = valid = 0
    for trial in arm.trials:
        results = by_task[trial.task_key]
        for record in trial.attempts:
            attempts[record.outcome if record and record.outcome else "interrupted"] += 1
        selected = trial.selected
        if selected and selected.outcome:
            valid += 1
            outcomes[selected.outcome] += 1
            results.append(float(selected.outcome == "passed"))
        elif trial.attempts:
            unresolved += 1
            if all(a and a.outcome == "infra_error" for a in trial.attempts):
                outcomes["infra_error"] += 1
        else:
            pending += 1
    rates = {k: fmean(v) if v else None for k, v in sorted(by_task.items())}
    represented = [rate for rate in rates.values() if rate is not None]
    missing = tuple(key for key, rate in rates.items() if rate is None)
    return ArmSummary(
        arm.arm_id,
        len(arm.trials),
        valid,
        unresolved,
        pending,
        dict(outcomes),
        dict(attempts),
        rates,
        missing,
        len(represented),
        len(rates),
        bootstrap(represented, samples=arm.bootstrap_samples, seed=arm.seed),
    )
