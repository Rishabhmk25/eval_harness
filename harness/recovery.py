"""Exclusive run ownership, immutable starts and scoped M2 Docker reconciliation."""

from __future__ import annotations

import fcntl
import json
import os
import re
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from harness.artifacts import _publish, load_record
from harness.budgets import RecoveryError
from harness.runner import AttemptIdentity
from harness.sandbox import HARNESS_LABEL_PREFIX, DockerClient, DockerError, ResourceLabels
from harness.tasks import validate_relative_posix_path
from harness.types import SCHEMA_VERSION, Attempt


def component(name: str) -> str:
    if "/" in validate_relative_posix_path(name):
        raise ValueError("Expected a single ID component")
    return name


@dataclass(frozen=True)
class History:
    arm_id: str
    task_key: str
    task_digest: str
    repeat: int
    attempts: tuple[Attempt | None, ...]

    @property
    def selected(self) -> Attempt | None:
        return next(
            (a for a in self.attempts if a and a.outcome not in (None, "infra_error")), None
        )

    @property
    def eligible(self) -> bool:
        return self.selected is None and not any(
            a and a.reason_code == "unknown_termination" for a in self.attempts
        )


def read_histories(directory: Path, plan: dict[str, Any]) -> list[History]:
    """Count every started directory, even when the writer died before its first event."""
    if plan["schema_version"] != SCHEMA_VERSION:
        raise RecoveryError("Unsupported manifest schema")
    histories = []
    for trial in plan["trials"]:
        arm = component(trial["arm_id"])
        task = validate_relative_posix_path(trial["task_key"])
        repeat = trial["repeat"]
        if task.count("/") != 1 or type(repeat) is not int or repeat < 0:
            raise RecoveryError("Invalid trial identity")
        root = directory / "trials" / arm / task / str(repeat)
        paths = set(root.glob("attempt-*"))
        if len(paths) > plan["policy"]["max_attempts"]:
            raise RecoveryError("Attempt cap exceeded")
        attempts = []
        for n in range(1, len(paths) + 1):
            path = root / f"attempt-{n}"
            if path not in paths or not path.is_dir() or path.is_symlink():
                raise RecoveryError("Invalid or missing attempt directory")
            identity = AttemptIdentity(plan["run_id"], arm, task, repeat, n)
            record = load_record(path)
            if record and (
                record.identity != identity.to_dict() or record.config_hash != plan["config_hash"]
            ):
                raise RecoveryError("Record identity or configuration changed")
            attempts.append(record)
        histories.append(History(arm, task, trial["task_digest"], repeat, tuple(attempts)))
    return histories


def docker(client: DockerClient, args: list[str]) -> str:
    result = client.run(args, timeout_s=30)
    if result.returncode:
        raise RecoveryError(f"Docker {args[0]} failed")
    return result.stdout.decode().strip()


def _reconcile(directory: Path, histories: list[History], client: DockerClient) -> None:
    run = directory.name
    expected = {}
    for h in histories:
        for n in range(1, len(h.attempts) + 1):
            identity = AttemptIdentity(run, h.arm_id, h.task_key, h.repeat, n)
            for role in ("agent", "grader"):
                expected[(identity.attempt_key, role)] = identity.to_labels(role=role).to_dict()
    scope = ResourceLabels(run, "agent").to_dict()
    prefix = HARNESS_LABEL_PREFIX
    del scope[f"{prefix}.role"]
    args = ["ps", "-aq", "--no-trunc"]
    for key, value in scope.items():
        args.extend(["--filter", f"label={key}={value}"])
    ids: list[str] = []
    try:
        if (directory / "gateway.json").exists():
            from harness.proxy.network import cleanup_gateway

            cleanup_gateway(directory, client)
        ids = docker(client, args).splitlines()
        for cid in ids:
            if not re.fullmatch("[0-9a-f]{64}", cid):
                raise RecoveryError("Invalid container ID")
            labels = json.loads(
                docker(client, ["inspect", "--format", "{{json .Config.Labels}}", cid])
            )
            if not isinstance(labels, dict) or not scope.items() <= labels.items():
                continue
            role = labels.get(f"{prefix}.role", "")
            if role == "gateway":
                raise RecoveryError("Unresolved gateway ownership")
            wanted = expected.get((labels.get(f"{prefix}.attempt_key", ""), role))
            if wanted and wanted.items() <= labels.items():
                docker(client, ["rm", "-f", cid])
    except (OSError, DockerError, RecoveryError, ValueError) as exc:
        with (directory / "recovery.jsonl").open("a") as log:
            log.write(json.dumps({"ids": ids, "error": type(exc).__name__}) + "\n")
        raise RecoveryError("Docker cleanup unverified, scheduling blocked") from exc


@contextmanager
def run_lock(directory: Path, *, resume: bool) -> Iterator[None]:
    component(directory.name)
    if not resume:
        directory.mkdir(parents=True, mode=0o700, exist_ok=False)
    if directory.is_symlink() or not directory.is_dir():
        raise RecoveryError("Invalid run directory")
    fd = os.open(directory / ".lock", os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW, 0o600)
    with os.fdopen(fd, "r+"):
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as exc:
            raise RecoveryError("Run already active") from exc
        yield


@contextmanager
def own_run(
    directory: Path, histories: list[History], client: DockerClient, *, inventory: bool = False
) -> Iterator[None]:
    """Called under run_lock. A hard kill leaves the process marker behind."""
    marker = directory / "owner.json"
    boot = Path("/proc/sys/kernel/random/boot_id").read_text().strip()
    if marker.exists():
        previous = json.loads(marker.read_text())
        pid = previous["pid"]
        if type(pid) is not int or pid <= 0 or not previous["boot"]:
            raise RecoveryError("Ambiguous owner")
        if previous["boot"] == boot:
            try:
                os.kill(pid, 0)
            except ProcessLookupError:
                pass
            else:
                raise RecoveryError("Owning process still active")
        inventory = True
    if inventory:
        _reconcile(directory, histories, client)
    _publish(marker, json.dumps({"pid": os.getpid(), "boot": boot}), mutable=True)
    try:
        yield
    finally:
        marker.unlink()
