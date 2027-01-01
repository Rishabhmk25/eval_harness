"""Benchmark fresh-container grading latency and host harness resource overhead."""

from __future__ import annotations

import json
import os
import platform
import resource
import subprocess
import time
import uuid
from pathlib import Path
from statistics import fmean, median
from typing import Any

from harness.sandbox import ContainerConfig, ContainerSandbox, ResourceLabels
from harness.scorers.coding import (
    _read_regular_tree,
    assemble_grader,
    invoke_grader,
    verify_grader,
)
from harness.tasks import load_task
from harness.types import Submission

TASKS = ("coding/atomic_export", "multifile/build_waves")
REPEATS = 5
GRADER_IMAGE = "eval-harness-grader:base"


def _host_info() -> dict[str, Any]:
    mem_mib = None
    try:
        for line in Path("/proc/meminfo").read_text(encoding="utf-8").splitlines():
            if line.startswith("MemTotal:"):
                mem_mib = round(int(line.split()[1]) / 1024)
                break
    except OSError:
        pass
    docker_ver = subprocess.run(
        ["docker", "version", "--format", "{{.Server.Version}}"],
        capture_output=True,
        text=True,
        check=False,
    ).stdout.strip()
    return {
        "os": f"{platform.system()} {platform.release()}",
        "cpus": os.cpu_count(),
        "ram_mib": mem_mib,
        "docker": docker_ver or "unknown",
        "python": platform.python_version(),
    }


def _bench_task(task_key: str, repeats: int) -> dict[str, Any]:
    task_dir = Path("tasks") / task_key
    task = load_task(task_dir)
    declared = set(task.output_files)
    sol_files = _read_regular_tree(task_dir / "solution")
    submission = Submission(
        {p: d.decode("utf-8") for p, d in sol_files.items() if p in declared}
    )

    rows: list[dict[str, float]] = []
    for _ in range(repeats):
        labels = ResourceLabels(run_id=f"bench-{uuid.uuid4().hex[:8]}", role="grader")
        sb = ContainerSandbox(ContainerConfig(image=GRADER_IMAGE, labels=labels))
        cpu0 = time.process_time()
        t0 = time.perf_counter()
        sb.start()
        t1 = time.perf_counter()
        try:
            assemble_grader(task, task_dir, submission, sb)
            t2 = time.perf_counter()
            res = invoke_grader(sb, timeout_s=30.0)
            t3 = time.perf_counter()
            grade = verify_grader(task, sb, res)
            t4 = time.perf_counter()
            if grade.correctness is not True:
                raise RuntimeError(f"Reference failed for {task_key}: {grade.reason}")
        finally:
            sb.stop()
        t5 = time.perf_counter()
        cpu1 = time.process_time()
        rows.append(
            {
                "start_ms": (t1 - t0) * 1000.0,
                "stage_ms": (t2 - t1) * 1000.0,
                "pytest_ms": (t3 - t2) * 1000.0,
                "verify_ms": (t4 - t3) * 1000.0,
                "stop_ms": (t5 - t4) * 1000.0,
                "total_ms": (t5 - t0) * 1000.0,
                "host_cpu_ms": (cpu1 - cpu0) * 1000.0,
            }
        )

    def stats(key: str) -> dict[str, float]:
        vals = [r[key] for r in rows]
        return {
            "median": round(median(vals), 1),
            "mean": round(fmean(vals), 1),
            "min": round(min(vals), 1),
            "max": round(max(vals), 1),
        }

    return {
        "task": task_key,
        "repeats": repeats,
        "start_ms": stats("start_ms"),
        "stage_ms": stats("stage_ms"),
        "pytest_ms": stats("pytest_ms"),
        "verify_ms": stats("verify_ms"),
        "stop_ms": stats("stop_ms"),
        "total_ms": stats("total_ms"),
        "host_cpu_ms": stats("host_cpu_ms"),
        "host_cpu_pct": round(
            median(r["host_cpu_ms"] / r["total_ms"] * 100.0 for r in rows), 2
        ),
    }


def main() -> None:
    baseline_rss_mib = round(resource.getrusage(resource.RUSAGE_SELF).ru_maxrss / 1024, 1)
    results = [_bench_task(t, REPEATS) for t in TASKS]
    peak_rss_mib = round(resource.getrusage(resource.RUSAGE_SELF).ru_maxrss / 1024, 1)
    report = {
        "host": _host_info(),
        "harness_rss_mib": {"baseline": baseline_rss_mib, "peak": peak_rss_mib},
        "tasks": results,
    }
    print(json.dumps(report, indent=2))


if __name__ == "__main__":
    main()
