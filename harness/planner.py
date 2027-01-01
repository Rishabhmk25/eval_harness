"""Deterministic experiment parsing, expansion, scheduling, and manifests (T2.1)."""

from __future__ import annotations

import hashlib
import json
import math
import random
from collections.abc import Mapping
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any, Literal, cast

import yaml

from harness.tasks import load_task
from harness.types import SCHEMA_VERSION, VALID_SPLITS, Limits, RunPolicy, Split, Task

Mode = Literal["fixture", "live", "replay", "report"]
VALID_MODES: frozenset[str] = frozenset({"fixture", "live", "replay", "report"})

_DEFAULT_LIMITS = Limits(
    max_model_calls=10,
    max_tokens=30_000,
    active_timeout_s=300.0,
    hard_timeout_s=900.0,
    grade_timeout_s=30.0,
)
_LIMIT_FIELDS = (
    "max_model_calls",
    "max_tokens",
    "active_timeout_s",
    "hard_timeout_s",
    "grade_timeout_s",
)
_REQUIRED_EXPERIMENT_FIELDS = frozenset(
    {
        "schema_version",
        "name",
        "mode",
        "split",
        "tasks",
        "arms",
        "limits",
        "repeats",
        "concurrency",
        "max_attempts",
        "max_transport_attempts",
        "max_upstream_requests",
        "max_total_tokens",
        "schedule_seed",
    }
)


class PlanError(ValueError):
    """Raised when an experiment definition violates section 2.4 rules."""


@dataclass(frozen=True)
class PlannedArm:
    id: str
    adapter: str
    provider: str
    model: str
    sampling: dict[str, Any]
    limits: Limits
    image_digest: str = ""
    prompt_digest: str = ""


@dataclass(frozen=True)
class PlannedTrial:
    """One unique (arm, task, repeat) entry in deterministic schedule order."""

    order_index: int
    arm_id: str
    task_key: str
    task_digest: str
    repeat: int
    limits: Limits


@dataclass(frozen=True)
class CostEstimate:
    """First-attempt, retry, and uncapped transmission cost bounds per section 6.1."""

    planned_trials: int
    first_attempt_logical_calls: int
    retry_logical_calls: int
    uncapped_transmissions: int
    logical_token_allowance: int
    configured_max_upstream_requests: int
    configured_max_total_tokens: int


@dataclass(frozen=True)
class ExperimentManifest:
    """Frozen experiment configuration ready for execution or audit."""

    schema_version: int
    name: str
    mode: Mode
    split: Split
    policy: RunPolicy
    arms: tuple[PlannedArm, ...]
    tasks: tuple[Task, ...]
    trials: tuple[PlannedTrial, ...]
    schedule_seed: int
    analysis: dict[str, Any]
    estimate: CostEstimate
    config_hash: str
    metadata: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return {
            "schema_version": self.schema_version,
            "name": self.name,
            "mode": self.mode,
            "split": self.split,
            "policy": asdict(self.policy),
            "arms": [asdict(arm) for arm in self.arms],
            "tasks": [
                {
                    "task_key": t.task_key,
                    "split": t.split,
                    "task_digest": t.task_digest,
                    "content_digest": t.content_digest,
                    "output_files": list(t.output_files),
                    "scorer": t.scorer,
                }
                for t in self.tasks
            ],
            "trials": [asdict(tr) for tr in self.trials],
            "schedule_seed": self.schedule_seed,
            "analysis": dict(self.analysis),
            "estimate": asdict(self.estimate),
            "config_hash": self.config_hash,
            "metadata": dict(self.metadata),
        }


def _check_no_placeholders(obj: Any, *, path: str = "experiment") -> None:
    if isinstance(obj, str) and "${" in obj:
        raise PlanError(f"Unresolved placeholder in {path}: {obj!r}")
    if isinstance(obj, Mapping):
        for k, v in obj.items():
            _check_no_placeholders(v, path=f"{path}.{k}")
    elif isinstance(obj, list):
        for i, item in enumerate(obj):
            _check_no_placeholders(item, path=f"{path}[{i}]")


def _resolve_limits(
    base: Limits,
    override: Mapping[str, Any] | None,
    *,
    tighten_only: bool = False,
    context: str = "limits",
) -> Limits:
    if override is None:
        return base
    unknown = set(override) - set(_LIMIT_FIELDS)
    if unknown:
        raise PlanError(f"Unknown limit fields {sorted(unknown)} in {context}")
    values = asdict(base)
    for key in _LIMIT_FIELDS:
        if key not in override:
            continue
        raw = override[key]
        if (
            type(raw) not in (int, float)
            or not math.isfinite(raw)
            or raw <= 0
            or (key in ("max_tokens", "max_model_calls") and type(raw) is not int)
        ):
            raise PlanError(f"{context}.{key} must be a positive number, got {raw!r}")
        if tighten_only and raw > values[key]:
            raise PlanError(
                f"{context}.{key}={raw} exceeds existing cap {values[key]}; "
                "task overrides may only tighten limits"
            )
        values[key] = int(raw) if key in ("max_model_calls", "max_tokens") else float(raw)
    return Limits(**values)


def _compute_config_hash(payload: dict[str, Any]) -> str:
    canonical = json.dumps(payload, sort_keys=True, separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(canonical).hexdigest()


def estimate_plan_cost(
    trials: tuple[PlannedTrial, ...],
    *,
    max_attempts: int,
    max_transport_attempts: int,
    max_upstream_requests: int,
    max_total_tokens: int,
) -> CostEstimate:
    """Compute exact uncapped cost estimates matching section 6.1."""
    first_calls = sum(tr.limits.max_model_calls for tr in trials)
    retry_calls = first_calls * max_attempts
    transmissions = retry_calls * max_transport_attempts
    logical_tokens = sum(tr.limits.max_tokens for tr in trials) * max_attempts
    return CostEstimate(
        planned_trials=len(trials),
        first_attempt_logical_calls=first_calls,
        retry_logical_calls=retry_calls,
        uncapped_transmissions=transmissions,
        logical_token_allowance=logical_tokens,
        configured_max_upstream_requests=max_upstream_requests,
        configured_max_total_tokens=max_total_tokens,
    )


def _schedule_trials(
    arms: tuple[PlannedArm, ...],
    tasks: tuple[Task, ...],
    repeats: int,
    seed: int,
) -> tuple[PlannedTrial, ...]:
    """Expand one trial per (arm, task, repeat), interleaving arms per (task, repeat) block."""
    rng = random.Random(seed)
    scheduled: list[PlannedTrial] = []
    idx = 0
    for repeat in range(repeats):
        for task in tasks:
            arm_order = list(arms)
            rng.shuffle(arm_order)
            for arm in arm_order:
                effective = _resolve_limits(
                    arm.limits,
                    task.limit_overrides,
                    tighten_only=True,
                    context=f"task({task.task_key}).limits",
                )
                scheduled.append(
                    PlannedTrial(
                        order_index=idx,
                        arm_id=arm.id,
                        task_key=task.task_key,
                        task_digest=task.task_digest,
                        repeat=repeat,
                        limits=effective,
                    )
                )
                idx += 1
    return tuple(scheduled)


def plan_experiment(
    experiment_path: Path,
    *,
    tasks_root: Path = Path("tasks"),
    concurrency_override: int | None = None,
) -> ExperimentManifest:
    """Parse an experiment YAML, validate split/caps, schedule trials, and freeze manifest."""
    if not experiment_path.is_file():
        raise PlanError(f"Experiment file not found: {experiment_path}")
    raw = yaml.safe_load(experiment_path.read_text(encoding="utf-8"))
    if not isinstance(raw, Mapping):
        raise PlanError(f"Experiment YAML must be a mapping: {experiment_path}")
    return _plan(raw, tasks_root, concurrency_override)


def _plan(
    raw: Mapping[str, Any], tasks_root: Path, concurrency_override: int | None = None
) -> ExperimentManifest:
    _check_no_placeholders(raw)

    missing = _REQUIRED_EXPERIMENT_FIELDS - set(raw.keys())
    if missing:
        raise PlanError(f"Missing required experiment fields: {sorted(missing)}")

    schema_version = raw["schema_version"]
    if schema_version != SCHEMA_VERSION:
        raise PlanError(f"Unsupported experiment schema_version: {schema_version!r}")

    mode = raw["mode"]
    if not isinstance(mode, str) or mode not in VALID_MODES:
        raise PlanError(f"Invalid mode {mode!r}; expected one of {sorted(VALID_MODES)}")

    split = raw["split"]
    if not isinstance(split, str) or split not in VALID_SPLITS:
        raise PlanError(f"Invalid split {split!r}; expected one of {sorted(VALID_SPLITS)}")

    for field_name in (
        "repeats",
        "concurrency",
        "max_attempts",
        "max_transport_attempts",
        "max_upstream_requests",
        "max_total_tokens",
        "schedule_seed",
    ):
        if type(raw[field_name]) is not int:
            raise PlanError(f"{field_name} must be an integer")
    settings: dict[str, Any] = {}
    if mode == "live":
        cap = raw.get("max_output_tokens", 1024)
        if type(cap) is not int or cap < 1:
            raise PlanError("max_output_tokens must be a positive integer")
        settings["max_output_tokens"] = cap
    repeats = int(raw["repeats"])
    concurrency = int(
        concurrency_override if concurrency_override is not None else raw["concurrency"]
    )
    max_attempts = int(raw["max_attempts"])
    max_transport_attempts = int(raw["max_transport_attempts"])
    max_upstream_requests = int(raw["max_upstream_requests"])
    max_total_tokens = int(raw["max_total_tokens"])
    schedule_seed = int(raw["schedule_seed"])

    if repeats < 1 or concurrency < 1 or max_attempts < 1:
        raise PlanError("repeats, concurrency, and max_attempts must be >= 1")
    if not 1 <= max_transport_attempts <= 4:
        raise PlanError("max_transport_attempts must be between 1 and 4 inclusive")
    if mode == "live":
        if max_upstream_requests <= 0 or max_total_tokens <= 0:
            raise PlanError(
                "Live experiments require positive max_upstream_requests and max_total_tokens"
            )
    else:
        if max_upstream_requests != 0 or max_total_tokens != 0:
            raise PlanError(
                f"Mode {mode!r} must have zero live ceilings "
                "(max_upstream_requests=0, max_total_tokens=0)"
            )

    base_limits = _resolve_limits(_DEFAULT_LIMITS, raw["limits"], context="limits")

    raw_tasks = raw["tasks"]
    if not isinstance(raw_tasks, list) or not raw_tasks:
        raise PlanError("tasks must be a non-empty list of pack/id keys")
    tasks: list[Task] = []
    seen_task_keys: set[str] = set()
    seen_content_digests: dict[str, str] = {}
    for task_key in raw_tasks:
        if not isinstance(task_key, str) or task_key.count("/") != 1:
            raise PlanError(f"Invalid task key {task_key!r}; expected pack/id")
        if task_key in seen_task_keys:
            raise PlanError(f"Duplicate task key in experiment: {task_key!r}")
        seen_task_keys.add(task_key)
        pack, task_id = task_key.split("/", 1)
        task = load_task(tasks_root / pack / task_id)
        if task.split != split:
            raise PlanError(
                f"Split mismatch: experiment requires {split!r}, "
                f"task {task.task_key!r} declares {task.split!r}"
            )
        if task.content_digest in seen_content_digests:
            existing = seen_content_digests[task.content_digest]
            raise PlanError(
                f"Duplicate task content detected between {existing!r} and {task.task_key!r}"
            )
        seen_content_digests[task.content_digest] = task.task_key
        tasks.append(task)
    tasks.sort(key=lambda t: t.task_key)
    tasks_tuple = tuple(tasks)

    raw_arms = raw["arms"]
    if not isinstance(raw_arms, list) or not raw_arms:
        raise PlanError("arms must be a non-empty list")
    arms: list[PlannedArm] = []
    seen_arm_ids: set[str] = set()
    for entry in raw_arms:
        if not isinstance(entry, Mapping):
            raise PlanError("Each arm entry must be a mapping")
        arm_id = str(entry["id"])
        if arm_id in seen_arm_ids:
            raise PlanError(f"Duplicate arm id: {arm_id!r}")
        seen_arm_ids.add(arm_id)
        arm_limits = _resolve_limits(
            base_limits,
            entry.get("limits"),
            context=f"arm({arm_id}).limits",
        )
        if entry.get("loop_reminder", False) is not False:
            if entry["loop_reminder"] is not True or entry["adapter"] != "react":
                raise PlanError("loop_reminder requires a ReAct arm and a boolean")
            settings.setdefault("loop_reminder_arms", []).append(arm_id)
        if entry.get("call_budget_notice", False) is not False:
            if entry["call_budget_notice"] is not True or entry["adapter"] != "react":
                raise PlanError("call_budget_notice requires a ReAct arm and a boolean")
            settings.setdefault("call_budget_notice_arms", []).append(arm_id)
        arms.append(
            PlannedArm(
                id=arm_id,
                adapter=str(entry["adapter"]),
                provider=str(entry["provider"]),
                model=str(entry["model"]),
                sampling=dict(entry.get("sampling", {})),
                limits=arm_limits,
                image_digest=str(entry.get("image_digest", "")),
                prompt_digest=str(entry.get("prompt_digest", "")),
            )
        )
    arms_tuple = tuple(arms)

    trials = _schedule_trials(arms_tuple, tasks_tuple, repeats, schedule_seed)
    estimate = estimate_plan_cost(
        trials,
        max_attempts=max_attempts,
        max_transport_attempts=max_transport_attempts,
        max_upstream_requests=max_upstream_requests,
        max_total_tokens=max_total_tokens,
    )
    policy = RunPolicy(
        split=cast(Split, split),
        max_attempts=max_attempts,
        max_transport_attempts=max_transport_attempts,
        max_upstream_requests=max_upstream_requests,
        max_total_tokens=max_total_tokens,
        concurrency=concurrency,
    )
    analysis = dict(
        raw.get("analysis", {"bootstrap_samples": 10000, "seed": 42, "min_coverage": 0.90})
    )

    hash_payload = {
        "schema_version": SCHEMA_VERSION,
        "name": str(raw["name"]),
        "mode": mode,
        "split": split,
        "policy": asdict(policy),
        "arms": [asdict(a) for a in arms_tuple],
        "tasks": [{"task_key": t.task_key, "task_digest": t.task_digest} for t in tasks_tuple],
        "trials": [asdict(t) for t in trials],
        "schedule_seed": schedule_seed,
        "analysis": analysis,
    }
    if settings:
        hash_payload["metadata"] = settings
    config_hash = _compute_config_hash(hash_payload)

    return ExperimentManifest(
        schema_version=SCHEMA_VERSION,
        name=str(raw["name"]),
        mode=cast(Mode, mode),
        split=cast(Split, split),
        policy=policy,
        arms=arms_tuple,
        tasks=tasks_tuple,
        trials=trials,
        schedule_seed=schedule_seed,
        analysis=analysis,
        estimate=estimate,
        config_hash=config_hash,
        metadata=settings,
    )


def restore_plan(saved: dict[str, Any], tasks_root: Path) -> ExperimentManifest:
    """Re-expand the original schedule and re-hash tasks, never trust saved trial limits."""
    meta = saved["metadata"]
    arms = [
        {
            **a,
            "loop_reminder": a["id"] in meta.get("loop_reminder_arms", []),
            "call_budget_notice": a["id"] in meta.get("call_budget_notice_arms", []),
        }
        for a in saved["arms"]
    ]
    config = {
        **saved["policy"],
        **{
            k: saved[k]
            for k in ("schema_version", "name", "split", "mode", "schedule_seed", "analysis")
        },
        "arms": arms,
        "limits": {},
        "tasks": [t["task_key"] for t in saved["tasks"]],
        "repeats": len(saved["trials"]) // (len(arms) * len(saved["tasks"])),
        "max_output_tokens": meta.get("max_output_tokens"),
    }
    result = _plan(config, tasks_root)
    for key, value in result.to_dict().items():
        if key not in {"config_hash", "metadata"} and value != saved[key]:
            raise PlanError(f"Changed frozen {key}")
    return result


def format_plan_summary(manifest: ExperimentManifest) -> str:
    """Format a concise operator-facing summary of the resolved plan and cost bounds."""
    est = manifest.estimate
    lines = [
        f"Plan: {manifest.name} (mode={manifest.mode}, split={manifest.split})",
        f"Config hash: {manifest.config_hash}",
        f"Trials: {est.planned_trials} ({len(manifest.arms)} arms x {len(manifest.tasks)} tasks)",
        f"First-attempt logical calls: {est.first_attempt_logical_calls}",
        f"Retry-ceiling logical calls (max_attempts={manifest.policy.max_attempts}): "
        f"{est.retry_logical_calls}",
        "Uncapped transmissions "
        f"(max_transport_attempts={manifest.policy.max_transport_attempts}): "
        f"{est.uncapped_transmissions}",
        f"Logical token allowance: {est.logical_token_allowance}",
        f"Live ceilings: max_upstream_requests={est.configured_max_upstream_requests}, "
        f"max_total_tokens={est.configured_max_total_tokens}",
    ]
    if manifest.mode == "live":
        lines.append(f"Output cap per call: {manifest.metadata['max_output_tokens']}")
    if manifest.metadata.get("call_budget_notice_arms"):
        lines.append(
            "Call-budget notice arms: "
            + ", ".join(manifest.metadata["call_budget_notice_arms"])
        )
    return "\n".join(lines)
