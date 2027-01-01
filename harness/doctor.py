"""Offline preflight diagnostics and capped live probe (T4.4)."""

from __future__ import annotations

import json
import shutil
import subprocess
from collections.abc import Callable
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any

from harness.llm import check_model_drift
from harness.runner import HostCapacity, probe_host_capacity
from harness.sandbox import HARNESS_LABEL_PREFIX
from harness.types import LLM, CallContext

PROBE_MAX_REQUESTS = 2
PROBE_MAX_TOKENS = 4_000
REQUIRED_IMAGES: tuple[str, ...] = (
    "eval-harness-react:base",
    "eval-harness-grader:base",
    "eval-harness-gateway:base",
)


@dataclass(frozen=True)
class StaleResourceReport:
    container_ids: tuple[str, ...]
    network_ids: tuple[str, ...]
    uncertain_ids: tuple[str, ...]


@dataclass(frozen=True)
class DoctorReport:
    docker_available: bool
    selinux_mode: str
    images_present: dict[str, bool]
    capacity: HostCapacity
    stale_resources: StaleResourceReport
    warnings: tuple[str, ...]
    ok: bool

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


def _run_cmd(argv: list[str], timeout_s: float = 15.0) -> subprocess.CompletedProcess[str]:
    return subprocess.run(argv, capture_output=True, text=True, timeout=timeout_s, check=False)


def _detect_selinux() -> str:
    if shutil.which("getenforce") is None:
        return "unavailable"
    proc = _run_cmd(["getenforce"])
    return proc.stdout.strip() if proc.returncode == 0 else "unknown"


def _inspect_stale_resources(
    run_cmd: Callable[[list[str]], subprocess.CompletedProcess[str]],
) -> StaleResourceReport:
    containers: list[str] = []
    networks: list[str] = []
    uncertain: list[str] = []

    c_proc = run_cmd(
        [
            "docker",
            "ps",
            "-a",
            "--filter",
            f"label={HARNESS_LABEL_PREFIX}.namespace=eval-harness",
            "--format",
            '{{.ID}}\t{{.Label "io.eval-harness.run_id"}}',
        ]
    )
    if c_proc.returncode == 0:
        for line in c_proc.stdout.splitlines():
            if not line.strip():
                continue
            parts = line.split("\t", 1)
            cid = parts[0].strip()
            run_id = parts[1].strip() if len(parts) > 1 else ""
            if run_id:
                containers.append(cid)
            else:
                uncertain.append(cid)

    n_proc = run_cmd(
        [
            "docker",
            "network",
            "ls",
            "--filter",
            f"label={HARNESS_LABEL_PREFIX}.namespace=eval-harness",
            "--format",
            '{{.ID}}\t{{.Label "io.eval-harness.run_id"}}',
        ]
    )
    if n_proc.returncode == 0:
        for line in n_proc.stdout.splitlines():
            if not line.strip():
                continue
            parts = line.split("\t", 1)
            nid = parts[0].strip()
            run_id = parts[1].strip() if len(parts) > 1 else ""
            if run_id:
                networks.append(nid)
            else:
                uncertain.append(nid)

    return StaleResourceReport(
        container_ids=tuple(containers),
        network_ids=tuple(networks),
        uncertain_ids=tuple(uncertain),
    )


def run_offline_doctor(
    *,
    runs_dir: Path = Path("runs"),
    command_runner: Callable[[list[str]], subprocess.CompletedProcess[str]] | None = None,
    capacity_probe: Callable[[Path], HostCapacity] = probe_host_capacity,
) -> DoctorReport:
    """Inspect host isolation, images, SELinux, headroom, and stale resources without deletion."""
    run_cmd = command_runner or _run_cmd
    warnings: list[str] = []

    docker_available = False
    try:
        info = run_cmd(["docker", "info", "--format", "{{.ServerVersion}}"])
        docker_available = info.returncode == 0
    except (FileNotFoundError, subprocess.TimeoutExpired):
        docker_available = False

    if not docker_available:
        warnings.append("Docker daemon is unavailable")

    images_present: dict[str, bool] = {}
    if docker_available:
        for image in REQUIRED_IMAGES:
            insp = run_cmd(["docker", "image", "inspect", image])
            images_present[image] = insp.returncode == 0
            if not images_present[image]:
                warnings.append(f"Missing required image: {image}")
        stale = _inspect_stale_resources(run_cmd)
        if stale.uncertain_ids:
            warnings.append(
                f"Uncertain resource ownership (not deleted): {list(stale.uncertain_ids)}"
            )
        if stale.container_ids or stale.network_ids:
            warnings.append(
                f"Found labeled harness resources (not deleted): "
                f"{len(stale.container_ids)} containers, {len(stale.network_ids)} networks"
            )
    else:
        for image in REQUIRED_IMAGES:
            images_present[image] = False
        stale = StaleResourceReport((), (), ())

    selinux_mode = _detect_selinux() if command_runner is None else "stubbed"
    capacity = capacity_probe(runs_dir)
    if capacity.free_disk_mib < 2048:
        warnings.append(f"Low disk headroom: {capacity.free_disk_mib} MiB free (< 2048 MiB)")

    ok = docker_available and all(images_present.get(img, False) for img in REQUIRED_IMAGES)
    return DoctorReport(
        docker_available=docker_available,
        selinux_mode=selinux_mode,
        images_present=images_present,
        capacity=capacity,
        stale_resources=stale,
        warnings=tuple(warnings),
        ok=ok,
    )


@dataclass(frozen=True)
class ProbeResult:
    ok: bool
    requests_sent: int
    tokens_used: int
    returned_model: str | None
    supports_tools: bool
    usage_present: bool
    drift_status: str
    error: str | None = None


@dataclass(frozen=True)
class _ProbeCallContext:
    call_id: str
    request_seq: int


def run_live_probe(
    llm: LLM,
    *,
    requested_model: str,
    live: bool,
    max_requests: int = PROBE_MAX_REQUESTS,
    max_tokens: int = PROBE_MAX_TOKENS,
    estimated_input_tokens: int = 128,
    max_output_tokens: int = 256,
) -> ProbeResult:
    """Run a bounded live compatibility probe. Requires ``live=True``."""
    if not live:
        raise ValueError("Live probe requires --live")
    if max_requests < 1 or max_requests > PROBE_MAX_REQUESTS:
        raise ValueError(f"Probe max_requests must be in [1, {PROBE_MAX_REQUESTS}]")
    if max_tokens < 1 or max_tokens > PROBE_MAX_TOKENS:
        raise ValueError(f"Probe max_tokens must be in [1, {PROBE_MAX_TOKENS}]")
    if estimated_input_tokens + max_output_tokens > max_tokens:
        return ProbeResult(
            ok=False,
            requests_sent=0,
            tokens_used=0,
            returned_model=None,
            supports_tools=False,
            usage_present=False,
            drift_status="unverified",
            error=f"Token reservation {estimated_input_tokens + max_output_tokens} "
            f"exceeds probe ceiling {max_tokens}",
        )

    probe_tools: list[dict[str, Any]] = [
        {
            "type": "function",
            "function": {
                "name": "ping",
                "description": "Echo a short token.",
                "parameters": {
                    "type": "object",
                    "properties": {"value": {"type": "string"}},
                    "required": ["value"],
                },
            },
        }
    ]
    ctx: CallContext = _ProbeCallContext(call_id="doctor-probe-1", request_seq=1)
    reply = llm.chat(
        [{"role": "user", "content": "Call ping with value 'ok'."}],
        probe_tools,
        ctx,
    )
    pt = reply.usage.prompt_tokens
    ct = reply.usage.completion_tokens
    usage_present = pt is not None and ct is not None
    tokens_used = (pt + ct) if (pt is not None and ct is not None) else 0
    supports_tools = bool(reply.message.get("tool_calls"))
    returned_model = reply.evidence.returned_model if reply.evidence else None

    if reply.evidence is not None:
        drift = check_model_drift(requested_model, reply.evidence)
        drift_status = drift.status
    else:
        drift_status = "revision_missing"

    error: str | None = None
    if returned_model is None:
        error = "Provider omitted model identity"
    elif drift_status == "model_mismatch":
        error = f"Model identity mismatch: returned {returned_model!r} != {requested_model!r}"
    elif not supports_tools:
        error = "Provider response did not include tool_calls"
    elif not usage_present:
        error = "Provider response omitted token usage fields"
    elif tokens_used > max_tokens:
        error = f"Probe tokens {tokens_used} exceeded ceiling {max_tokens}"

    return ProbeResult(
        ok=(error is None),
        requests_sent=reply.usage.upstream_requests or 1,
        tokens_used=tokens_used,
        returned_model=returned_model,
        supports_tools=supports_tools,
        usage_present=usage_present,
        drift_status=drift_status,
        error=error,
    )


def format_doctor_report(report: DoctorReport, *, as_json: bool = False) -> str:
    if as_json:
        return json.dumps(report.to_dict(), sort_keys=True, indent=2) + "\n"
    lines = [
        f"Doctor OK: {report.ok}",
        f"Docker available: {report.docker_available}",
        f"SELinux: {report.selinux_mode}",
        f"Capacity: {report.capacity.available_ram_mib} MiB RAM, "
        f"{report.capacity.logical_cpus} CPUs, {report.capacity.free_disk_mib} MiB disk free",
        "Images:",
    ]
    for image, present in sorted(report.images_present.items()):
        lines.append(f"  - {image}: {'present' if present else 'missing'}")
    if report.warnings:
        lines.append("Warnings:")
        for w in report.warnings:
            lines.append(f"  - {w}")
    return "\n".join(lines) + "\n"
