"""Persistent execution and offline re-execution of frozen M2 ReAct experiments."""

from __future__ import annotations

import hashlib
import json
import subprocess
import time
import zipfile
from collections.abc import Callable
from contextlib import ExitStack
from dataclasses import asdict, dataclass, replace
from pathlib import Path
from typing import Any

from harness.adapters.direct import DirectAdapter
from harness.adapters.react import ReActAdapter
from harness.artifacts import AttemptWriter, ReplayError, _publish, load_record
from harness.budgets import AdmissionJournal, RecoveryError
from harness.cache import RecordingLLM, ReplayLLM, ReplayWriter, decode_reply, digest, no_upstream
from harness.llm import (
    FakeLLM,
    ProviderConfig,
    resolve_provider_api_key,
)
from harness.planner import ExperimentManifest, PlannedArm, PlannedTrial, estimate_plan_cost
from harness.proxy.accounting import gateway_account
from harness.proxy.network import HostRelay, gateway_run
from harness.ratelimit import RateLimiter
from harness.recovery import History, component, docker, own_run, read_histories, run_lock
from harness.runner import (
    AttemptExecution,
    AttemptIdentity,
    HostCapacity,
    RunResult,
    run_experiment,
    run_single_attempt,
)
from harness.sandbox import ContainerConfig, ContainerSandbox, DockerClient, SubprocessDockerClient
from harness.scorers.coding import CodingScorer
from harness.tasks import load_task, validate_relative_posix_path
from harness.types import LLM, Limits, Reply, RunPolicy


@dataclass(frozen=True)
class Job:
    trial: PlannedTrial
    writer: AttemptWriter
    config_hash: str
    journal: AdmissionJournal | None
    limiter: RateLimiter | None


def _images(client: DockerClient, manifest: ExperimentManifest) -> dict[str, str]:
    images = {a.id: a.image_digest or "eval-harness-react:base" for a in manifest.arms}
    if manifest.mode == "live":
        images["gateway_image"] = "eval-harness-gateway:base"
    images["grader_image"] = "eval-harness-grader:base"
    return {
        name: docker(client, ["image", "inspect", "--format", "{{.Id}}", image])
        for name, image in images.items()
    }


def _config_hash(saved: dict[str, Any]) -> str:
    return digest(
        {key: value for key, value in saved.items() if key not in ("run_id", "config_hash")}
    )


def _freeze(
    manifest: ExperimentManifest, *, snapshot: Path | None = None, **runtime: Any
) -> ExperimentManifest:
    root = Path(__file__).resolve().parents[1]
    commit = subprocess.run(
        ["git", "rev-parse", "HEAD"], cwd=root, capture_output=True, text=True
    ).stdout.strip()
    files = [root / "uv.lock", *sorted((root / "harness").rglob("*.py"))]
    contents = {str(p.relative_to(root)): p.read_bytes() for p in files if p.is_file()}
    sources = {k: hashlib.sha256(data).hexdigest() for k, data in contents.items()}
    if snapshot:
        with zipfile.ZipFile(snapshot, "x", compression=zipfile.ZIP_DEFLATED) as archive:
            for name, data in contents.items():
                archive.writestr(name, data)
    metadata = {
        **manifest.metadata,
        **runtime,
        "git_commit": commit,
        "source": digest(sources),
        "grader_digest": digest(
            [runtime["images"].get("grader_image"), sources["harness/scorers/coding.py"]]
        ),
    }
    frozen = replace(manifest, metadata=metadata)
    return replace(frozen, config_hash=_config_hash(frozen.to_dict()))


def _worker(job: Job, plan: ExperimentManifest, tasks_root: Path, llm: LLM) -> AttemptExecution:
    writer = job.writer
    identity = writer.identity
    task_dir = tasks_root / identity.task_key
    task = load_task(task_dir)
    if task.task_digest != job.trial.task_digest:
        raise RecoveryError("Changed task digest")
    images = plan.metadata["images"]
    scorer = CodingScorer(
        task_dir,
        lambda: ContainerSandbox(
            ContainerConfig(images["grader_image"], identity.to_labels(role="grader"))
        ),
        timeout_s=job.trial.limits.grade_timeout_s,
    )
    arm = next(a for a in plan.arms if a.id == identity.arm_id)
    if task.scorer == "tools" and arm.adapter != "react":
        raise ValueError("Tool pack requires built-in ReAct")
    adapter: Any = (
        DirectAdapter(legacy=plan.metadata.get("trace_version", 1) < 2)
        if arm.adapter == "direct"
        else ReActAdapter(
            detailed=plan.metadata.get("trace_version", 1) >= 2,
            clock=writer.clock,
            loop_reminder=arm.id in plan.metadata.get("loop_reminder_arms", []),
            call_budget_notice=arm.id in plan.metadata.get("call_budget_notice_arms", []),
        )
    )
    return run_single_attempt(
        identity,
        task,
        task_dir,
        adapter,
        llm,
        lambda labels: ContainerSandbox(ContainerConfig(images[identity.arm_id], labels)),
        scorer,
        limits=job.trial.limits,
        writer=writer,
        config_hash=job.config_hash,
        git_commit=plan.metadata["git_commit"],
    )


def _schedule(
    plan: ExperimentManifest,
    directory: Path,
    histories: list[History],
    execute: Callable[[Job], AttemptExecution],
    capacity: HostCapacity | None,
    journal: AdmissionJournal | None,
    limiter: RateLimiter | None,
) -> RunResult:
    completed: list[AttemptExecution] = []
    while True:
        starts = {
            t.order_index: len(h.attempts) + 1
            for t, h in zip(plan.trials, histories, strict=True)
            if h.eligible and len(h.attempts) < plan.policy.max_attempts
        }
        todo = tuple(t for t in plan.trials if t.order_index in starts)
        if not todo:
            return RunResult(tuple(completed), (), ())

        def launch(trial: PlannedTrial, starts: dict[int, int] = starts) -> AttemptExecution:
            identity = AttemptIdentity(
                directory.name,
                trial.arm_id,
                trial.task_key,
                trial.repeat,
                starts[trial.order_index],
            )
            writer = AttemptWriter(directory.parent, identity, time.monotonic())
            result = execute(Job(trial, writer, plan.config_hash, journal, limiter))
            if (
                not writer.closed
                or result.identity != identity
                or not result.record
                or (result.record.config_hash != plan.config_hash)
            ):
                raise RecoveryError("Worker did not commit the expected attempt")
            if result.infra_reason in ("DockerTimeoutError", "DockerError"):
                raise RecoveryError("Docker control failed, reconcile before scheduling")
            return result

        wave = run_experiment(
            replace(plan, trials=todo),
            launch,
            host_capacity=capacity,
            has_gateway="gateway_image" in plan.metadata["images"],
            ceiling_check=journal.ceiling if journal else None,
        )
        completed.extend(wave.completed)
        if wave.stop_reason or wave.worker_errors:
            return replace(wave, completed=tuple(completed))
        histories = read_histories(directory, {**plan.to_dict(), "run_id": directory.name})


def run_plan(
    manifest: ExperimentManifest,
    run_id: str,
    *,
    runs_dir: Path = Path("runs"),
    resume: bool = False,
    tasks_root: Path = Path("tasks"),
    fixture: Path | None = None,
    provider: ProviderConfig | None = None,
    account_alias: str | None = None,
    max_output_tokens: int | None = None,
    gateway_fixture: Callable[[dict[str, Any]], dict[str, Any]] | None = None,
    cache_dir: Path = Path("cache"),
    execute: Callable[[Job], AttemptExecution] | None = None,
    recovery_client: DockerClient | None = None,
    host_capacity: HostCapacity | None = None,
) -> RunResult:
    """Run or resume. The result describes newly launched work only."""
    directory = runs_dir / component(run_id)
    client = recovery_client or SubprocessDockerClient()
    arms = {component(a.id): a for a in manifest.arms}
    if any(a.adapter not in ("react", "direct") for a in manifest.arms) or (
        {"grader_image", "gateway_image"} & arms.keys()
    ):
        raise ValueError("Unsupported arm adapter")
    scripts: dict[tuple[str, str], list[Reply]] = {}
    fixture_hash = None
    key = None
    if manifest.mode == "live":
        cap = manifest.metadata.get("max_output_tokens", 1024)
        if max_output_tokens is None:
            max_output_tokens = cap
        if manifest.metadata.get("max_output_tokens") and max_output_tokens != cap:
            raise ValueError("Output cap differs from plan")
        if (
            not provider
            or not account_alias
            or max_output_tokens < 1
            or (
                {a.provider for a in manifest.arms} != {provider.name}
                or len({a.model for a in manifest.arms}) != 1
            )
        ):
            raise ValueError("A live plan requires a single configured provider/model and account")
        if not execute:
            if any(a.sampling != manifest.arms[0].sampling for a in manifest.arms):
                raise ValueError("Gateway requires identical sampling settings")
            if gateway_fixture is None:
                key = resolve_provider_api_key(provider)
    elif manifest.mode == "fixture" and not provider and not account_alias:
        if not execute:
            data = json.loads(
                (
                    fixture or Path("fixtures/replies") / f"{component(manifest.name)}.json"
                ).read_text()
            )
            fixture_hash = digest(data)
            for t in manifest.trials:
                scripts[t.task_key, t.arm_id] = [
                    decode_reply(r) for r in data[t.task_key][t.arm_id]
                ]
    else:
        raise ValueError("Expected a fixture plan or an explicitly configured live plan")

    if not execute:
        for task in manifest.tasks:
            if load_task(tasks_root / task.task_key).task_digest != task.task_digest:
                raise RecoveryError("Changed task digest")
    with run_lock(directory, resume=resume), ExitStack() as stack:
        path = directory / "manifest.json"
        plan = _freeze(
            manifest,
            images={} if execute else _images(client, manifest),
            fixture="gateway-test" if gateway_fixture else fixture_hash,
            trace_version=2,
            snapshot=None if resume else directory / "source.zip",
            account_alias=account_alias,
            provider=asdict(provider) if provider else None,
            max_output_tokens=max_output_tokens if provider else None,
        )
        saved = {**plan.to_dict(), "run_id": run_id}
        if resume:
            if not path.is_file() or digest(json.loads(path.read_text())) != digest(saved):
                raise RecoveryError("Changed configuration or run identity")
        else:
            _publish(path, json.dumps(saved, allow_nan=False))
        histories = read_histories(directory, saved)
        stack.enter_context(
            own_run(directory, histories, client, inventory=resume and execute is None)
        )
        relay = None
        journal = None
        limiter = None
        if provider and account_alias and max_output_tokens:
            if not execute:
                relay = stack.enter_context(
                    gateway_run(
                        directory,
                        plan.policy,
                        provider,
                        model=plan.arms[0].model,
                        sampling=plan.arms[0].sampling,
                        account_alias=account_alias,
                        config_hash=plan.config_hash,
                        cache_dir=cache_dir,
                        max_output_tokens=max_output_tokens,
                        fixture=gateway_fixture,
                        api_key=key,
                        resume=resume,
                        owned=True,
                        image=plan.metadata["images"]["gateway_image"],
                    )
                )
                journal = relay.journal
            else:
                account = stack.enter_context(
                    gateway_account(
                        directory,
                        plan.policy,
                        provider,
                        account_alias=account_alias,
                        model=plan.arms[0].model,
                        max_output_tokens=max_output_tokens,
                        cache_dir=cache_dir,
                        resume=resume,
                    )
                )
                journal, limiter = account.journal, account.limiter

        def worker(job: Job) -> AttemptExecution:
            arm = arms[job.trial.arm_id]
            llm: LLM
            if relay:
                llm = HostRelay(relay, job.writer.identity, job.trial.limits)
            else:
                llm = FakeLLM(scripts[job.trial.task_key, arm.id])
            recorder = RecordingLLM(llm, job.writer, arm, plan.metadata["max_output_tokens"])
            return _worker(job, plan, tasks_root, recorder)

        return _schedule(
            plan, directory, histories, execute or worker, host_capacity, journal, limiter
        )


def replay_attempt(
    source: AttemptIdentity,
    run_id: str,
    *,
    runs_dir: Path = Path("runs"),
    tasks_root: Path = Path("tasks"),
    limiter: RateLimiter | None = None,
    dispatch: Callable[[], object] = no_upstream,
    use_local_images: bool = False,
) -> AttemptExecution:
    """Rebuild one derived trial from a committed source without a fixture or provider key."""
    directory = runs_dir / component(source.run_id)
    derived = runs_dir / component(run_id)
    if validate_relative_posix_path(source.task_key).count("/") != 1:
        raise ReplayError(1, "invalid source task")
    saved = json.loads((directory / "manifest.json").read_text())
    if _config_hash(saved) != saved["config_hash"]:
        raise ReplayError(1, "changed source manifest")
    matched = [
        t
        for t in saved["trials"]
        if (t["arm_id"], t["task_key"], t["repeat"])
        == (source.arm_id, source.task_key, source.repeat)
    ]
    if saved["run_id"] != source.run_id or len(matched) != 1 or source.attempt_number < 1:
        raise ReplayError(1, "wrong source attempt or repeat")
    path = (
        directory
        / "trials"
        / component(source.arm_id)
        / source.task_key
        / str(source.repeat)
        / (f"attempt-{source.attempt_number}")
    )
    record = load_record(path)
    if (
        not record
        or record.identity != source.to_dict()
        or record.config_hash != saved["config_hash"]
    ):
        raise ReplayError(1, "missing or mismatched source attempt")
    trial_data = matched[0]
    arm_data = next(a for a in saved["arms"] if a["id"] == source.arm_id)

    trial = PlannedTrial(**{**trial_data, "limits": Limits(**trial_data["limits"])})
    arm = PlannedArm(**{**arm_data, "limits": Limits(**arm_data["limits"])})
    task = load_task(tasks_root / source.task_key)
    if task.task_digest != trial.task_digest:
        raise ReplayError(1, "changed source task digest")
    policy = RunPolicy(
        **{
            **saved["policy"],
            "max_upstream_requests": 0,
            "max_total_tokens": 0,
            "max_attempts": 1,
            "concurrency": 1,
        }
    )
    estimate = estimate_plan_cost(
        (trial,),
        max_attempts=1,
        max_transport_attempts=policy.max_transport_attempts,
        max_upstream_requests=0,
        max_total_tokens=0,
    )
    metadata = {**saved["metadata"], "source_attempt": source.attempt_key}
    plan = ExperimentManifest(
        saved["schema_version"],
        saved["name"],
        "replay",
        saved["split"],
        policy,
        (arm,),
        (task,),
        (trial,),
        saved["schedule_seed"],
        saved["analysis"],
        estimate,
        saved["config_hash"],
        metadata,
    )
    client = SubprocessDockerClient()
    images = metadata["images"]
    if use_local_images:
        current = _images(client, plan)
        plan = _freeze(plan, images=current, source_images=images, replay_images="local")
    else:
        for name in (arm.id, "grader_image"):
            try:
                actual = docker(client, ["image", "inspect", "--format", "{{.Id}}", images[name]])
            except RecoveryError as exc:
                raise ReplayError(
                    1,
                    f"frozen {name} image unavailable. Restore it or use "
                    "--use-local-images for a separate comparison",
                ) from exc
            if actual != images[name]:
                raise ReplayError(1, "changed replay image")
        plan = _freeze(plan, images=images, replay_images="frozen")
    with run_lock(derived, resume=False), own_run(derived, [], SubprocessDockerClient()):
        _publish(derived / "manifest.json", json.dumps({**plan.to_dict(), "run_id": run_id}))
        identity = replace(source, run_id=run_id, attempt_number=1)
        writer = ReplayWriter(runs_dir, identity, source, path, record)
        llm = ReplayLLM(
            source,
            path,
            writer,
            arm,
            max_output_tokens=metadata["max_output_tokens"],
            limiter=limiter,
            dispatch=dispatch,
        )
        return _worker(Job(trial, writer, plan.config_hash, None, None), plan, tasks_root, llm)
