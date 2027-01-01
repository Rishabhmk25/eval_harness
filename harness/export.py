"""Prepare the fixed B1 comparison for manual review inside the private run directory."""

import hashlib
import json
import re
import tempfile
import zipfile
from pathlib import Path

from harness.analysis.diff import compare
from harness.analysis.statistics import load_arm, summarize
from harness.budgets import AdmissionJournal
from harness.cache import digest
from harness.events import read_trace
from harness.experiment import _config_hash
from harness.planner import plan_experiment
from harness.recovery import run_lock
from harness.types import VALID_OUTCOMES

CARD_SHA256 = "1d66464a26703fc5d3ba303b3c9cc9f09212f2a4af58691b7532247227b2d9d9"

KINDS = VALID_OUTCOMES | {
    "setup",
    "solve",
    "model_request",
    "model_response",
    "tool_result",
    "limit_reached",
    "loop_reminder",
    "collect",
    "grade",
    "interrupted",
}


def prepare(directory: Path, *, publish: bool = False) -> Path:
    """Derive all public labels from the checked-in plan. Never copy free text."""
    if directory.is_symlink():
        raise ValueError("Invalid run directory")
    if not re.fullmatch(r"[A-Za-z0-9_-]{1,80}", directory.name):
        raise ValueError("Invalid run ID")
    manifest = plan_experiment(Path("experiments/agents.yaml"))
    plan = manifest.to_dict()
    saved = json.loads((directory / "manifest.json").read_text())
    if (
        saved["run_id"] != directory.name
        or saved["metadata"].get("fixture") is not None
        or _config_hash(saved) != saved["config_hash"]
        or any(saved.get(k) != v for k, v in plan.items() if k not in {"metadata", "config_hash"})
    ):
        raise ValueError("Expected the frozen agents.yaml plan")
    # Never derive a public identifier or a numeric value from arbitrary metadata.
    if json.dumps(saved["trials"], sort_keys=True) != json.dumps(plan["trials"], sort_keys=True):
        raise ValueError("Trial types differ from the reviewed plan")
    arms = [load_arm(directory, arm["id"]) for arm in plan["arms"]]
    pair = compare(*arms)
    summary: dict[str, dict[str, object]] = {}
    records = []
    trace = None
    for arm in arms:
        stats = summarize(arm)
        if stats.pending:
            raise ValueError("Pending trials prevent release")
        summary[arm.arm_id] = {
            "valid": stats.valid,
            "unresolved": stats.unresolved,
            "pass_rate": stats.score.mean,
        }
        for trial in arm.trials:
            attempt = trial.selected or trial.attempts[-1]
            if not attempt or attempt.outcome not in VALID_OUTCOMES:
                raise ValueError("Incomplete attempt requires private review")
            row = {
                "arm": trial.arm_id,
                "task": trial.task_key,
                "repeat": trial.repeat,
                "outcome": attempt.outcome,
            }
            records.append(row)
            if trace is None and trial.selected and trial.arm_id == "react":
                attempt_number = trial.selected.identity["attempt_number"]
                path = (
                    directory
                    / "trials"
                    / trial.arm_id
                    / trial.task_key
                    / str(trial.repeat)
                    / f"attempt-{attempt_number}"
                    / "events.jsonl"
                )
                log = read_trace(path)
                if log.issues:
                    raise ValueError("Damaged trace")
                trace = {
                    "trial": row,
                    "events": [
                        {
                            "seq": e.seq,
                            "kind": e.kind
                            if isinstance(e.kind, str) and e.kind in KINDS
                            else "other",
                        }
                        for e in log.events[:12]
                    ],
                }
    if len(records) != 60 or pair.planned_pairs != 30 or trace is None:
        raise ValueError("Expected 60 trials, 30 planned pairs and one conclusive ReAct trace")
    summary["direct_minus_react"] = {
        "valid_pairs": pair.valid_pairs,
        "matched_tasks": pair.matched_tasks,
        "provisional": pair.provisional,
        "difference_pp": pair.difference_pp.mean,
        "interval_pp": pair.difference_pp.interval,
    }
    files = {"trials.json": records, "summary.json": summary, "trace.json": trace}
    target = directory / "review"
    destination = Path("results/B1") / directory.name if publish else target
    if publish:
        if destination.parent.is_symlink() or destination.parent.parent.is_symlink():
            raise ValueError("Invalid results directory")
        meta = saved["metadata"]
        if (
            meta.get("provider", {}).get("name") != manifest.arms[0].provider
            or meta.get("max_output_tokens") != manifest.metadata["max_output_tokens"]
            or meta.get("loop_reminder_arms")
        ):
            raise ValueError("Unexpected live settings")
        names = ["react", "direct", "grader_image"]
        if meta.get("trace_version", 1) >= 2:
            names.append("gateway_image")
            with zipfile.ZipFile(directory / "source.zip") as archive:
                source_hashes = {
                    name: hashlib.sha256(archive.read(name)).hexdigest()
                    for name in archive.namelist()
                }
                if len(source_hashes) != len(archive.namelist()) or digest(
                    source_hashes
                ) != meta.get("source"):
                    raise ValueError("Changed source snapshot")
        if (
            any(
                not re.fullmatch(r"sha256:[a-f0-9]{64}", meta["images"].get(name, ""))
                for name in names
            )
            or meta["images"]["react"] != meta["images"]["direct"]
        ):
            raise ValueError("Missing or inconsistent image provenance")
        journal = AdmissionJournal(directory, manifest.policy, resume=True)
        if (
            journal.holds
            or not journal.settled
            or journal.identity_mismatch
            or len(journal.settled) > manifest.policy.max_upstream_requests
            or sum(journal.settled.values()) > manifest.policy.max_total_tokens
        ):
            raise ValueError("Incomplete or inconsistent admission journal")
        expected_keys = {
            f"{directory.name}/{t.arm_id}/{t.task_key}/{t.repeat}/attempt-1"
            for t in manifest.trials
        }
        if {journal.attempts[tx] for tx in journal.settled} != expected_keys:
            raise ValueError("Unexpected journal trial identities")
        if target.is_symlink() or not target.is_dir():
            raise ValueError("Prepare a private review first")
        destination.parent.mkdir(parents=True, exist_ok=True)
    if destination.exists() or destination.is_symlink():
        raise FileExistsError("Review destination already exists")
    with tempfile.TemporaryDirectory(dir=destination.parent) as temp:
        stage = Path(temp)
        for name, data in files.items():
            (stage / name).write_text(json.dumps(data, indent=2, allow_nan=False) + "\n")
        card = Path("experiments/agents.md").read_bytes()
        if hashlib.sha256(card).hexdigest() != CARD_SHA256:
            raise ValueError("Experiment card changed since review")
        (stage / "agents.md").write_bytes(card)
        if publish:
            # Rebuild from the allowlist so extra private files cannot be copied.
            for file in stage.iterdir():
                reviewed = target / file.name
                if reviewed.is_symlink() or reviewed.read_bytes() != file.read_bytes():
                    raise ValueError("Candidate changed since review")
        stage.rename(destination)
    return destination


def export_run(run_id: str, *, runs_dir: Path = Path("runs"), publish: bool = False) -> Path:
    """Prepare a private allowlisted bundle or release an explicitly approved candidate."""
    if not re.fullmatch(r"[A-Za-z0-9_-]{1,80}", run_id):
        raise ValueError("Invalid run ID")
    directory = runs_dir / run_id
    with run_lock(directory, resume=True):
        return prepare(directory, publish=publish)
