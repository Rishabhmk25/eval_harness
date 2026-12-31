"""Regrade saved coding trial submissions in fresh Docker grader containers."""

from __future__ import annotations

import argparse
import json
from collections.abc import Callable
from pathlib import Path
from typing import Any

from harness.artifacts import load_record
from harness.sandbox import ContainerConfig, ContainerSandbox, ResourceLabels
from harness.scorers.coding import CodingScorer
from harness.tasks import load_task, validate_output_files
from harness.types import Grade, Submission, Task

DEFAULT_GRADER_IMAGE = "eval-harness-grader:base"


def _load_saved_submission(task: Task, outputs_dir: Path) -> Submission:
    """Read declared output files saved by a completed attempt."""
    files: dict[str, str] = {}
    for rel in validate_output_files(list(task.output_files)):
        path = outputs_dir / rel
        if not path.is_file() or path.is_symlink():
            raise FileNotFoundError(f"Missing saved output file: {rel}")
        files[rel] = path.read_text(encoding="utf-8")
    return Submission(files=files)


def _default_scorer_factory(
    task_dir: Path,
    grader_image: str,
    timeout_s: float,
    run_id: str,
) -> CodingScorer:
    counter = 0

    def make_grader() -> ContainerSandbox:
        nonlocal counter
        counter += 1
        labels = ResourceLabels(
            run_id=run_id,
            role="grader",
            arm_id="regrade",
            task_key=task_dir.name,
            attempt_number=counter,
        )
        return ContainerSandbox(ContainerConfig(grader_image, labels))

    return CodingScorer(task_dir, make_grader, timeout_s=timeout_s)


def regrade_run(
    run_dir: Path,
    *,
    tasks_root: Path = Path("tasks"),
    grader_image: str = DEFAULT_GRADER_IMAGE,
    timeout_s: float = 30.0,
    allow_digest_mismatch: bool = False,
    scorer_factory: Callable[[Path, str, float, str], Any] | None = None,
) -> dict[str, Any]:
    """Regrade every coding trial with saved outputs in ``run_dir``."""
    manifest_path = run_dir / "manifest.json"
    if not manifest_path.is_file():
        raise FileNotFoundError(f"Missing manifest.json in {run_dir}")
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    run_id = manifest["run_id"]
    frozen_digests = {
        trial["task_key"]: trial.get("task_digest") for trial in manifest.get("trials", [])
    }

    records = sorted((run_dir / "trials").rglob("record.json"))
    make_scorer = scorer_factory or _default_scorer_factory
    scorers: dict[str, Any] = {}
    tasks: dict[str, Task] = {}

    checked = 0
    matches = 0
    mismatches = 0
    skipped = 0
    details: list[dict[str, Any]] = []

    for rec_path in records:
        record = load_record(rec_path.parent)
        if record is None:
            raise FileNotFoundError(f"Could not load record from {rec_path.parent}")
        identity = record.identity
        task_key = identity["task_key"]
        task_dir = tasks_root / task_key
        if task_key not in tasks:
            task = load_task(task_dir)
            expected_digest = frozen_digests.get(task_key)
            if (
                expected_digest
                and task.task_digest != expected_digest
                and not allow_digest_mismatch
            ):
                raise ValueError(
                    f"Task digest mismatch for {task_key}: "
                    f"expected {expected_digest}, got {task.task_digest}"
                )
            tasks[task_key] = task
        task = tasks[task_key]
        if task.scorer != "pytest":
            skipped += 1
            continue

        outputs_dir = rec_path.parent / "outputs"
        if not outputs_dir.is_dir():
            skipped += 1
            details.append(
                {
                    "arm": identity["arm_id"],
                    "task": task_key,
                    "repeat": identity["repeat"],
                    "status": "skipped",
                    "reason": "missing_outputs_dir",
                }
            )
            continue

        if task_key not in scorers:
            scorers[task_key] = make_scorer(task_dir, grader_image, timeout_s, run_id)

        try:
            submission = _load_saved_submission(task, outputs_dir)
            grade: Grade = scorers[task_key].score(task, submission)
        except FileNotFoundError as exc:
            grade = Grade(False, f"missing_output:{exc}")

        checked += 1
        recorded_correct = record.correctness
        matched = grade.correctness == recorded_correct
        if matched:
            matches += 1
        else:
            mismatches += 1
        details.append(
            {
                "arm": identity["arm_id"],
                "task": task_key,
                "repeat": identity["repeat"],
                "outcome": record.outcome,
                "recorded_correct": recorded_correct,
                "regraded_correct": grade.correctness,
                "regraded_reason": grade.reason,
                "matched": matched,
            }
        )

    return {
        "run_id": run_id,
        "grader_image": grader_image,
        "checked": checked,
        "matches": matches,
        "mismatches": mismatches,
        "skipped": skipped,
        "details": details,
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("run_id", help="Run ID under --runs-dir (or path to a run directory).")
    parser.add_argument("--runs-dir", type=Path, default=Path("runs"))
    parser.add_argument("--tasks-root", type=Path, default=Path("tasks"))
    parser.add_argument("--grader-image", default=DEFAULT_GRADER_IMAGE)
    parser.add_argument("--timeout-s", type=float, default=30.0)
    parser.add_argument("--allow-digest-mismatch", action="store_true")
    parser.add_argument("--json", action="store_true", help="Print full JSON report.")
    args = parser.parse_args(argv)

    run_path = Path(args.run_id)
    run_dir = run_path if run_path.is_dir() else args.runs_dir / args.run_id
    summary = regrade_run(
        run_dir,
        tasks_root=args.tasks_root,
        grader_image=args.grader_image,
        timeout_s=args.timeout_s,
        allow_digest_mismatch=args.allow_digest_mismatch,
    )
    if args.json:
        print(json.dumps(summary, indent=2))
    else:
        print(
            f"run={summary['run_id']} checked={summary['checked']} "
            f"matches={summary['matches']} mismatches={summary['mismatches']} "
            f"skipped={summary['skipped']}"
        )
        for row in summary["details"]:
            if row.get("matched") is False:
                print(
                    f"  MISMATCH {row['arm']} {row['task']} r{row['repeat']}: "
                    f"recorded={row['recorded_correct']} regraded={row['regraded_correct']} "
                    f"({row['regraded_reason']})"
                )
    return 0 if summary["mismatches"] == 0 else 1


if __name__ == "__main__":
    raise SystemExit(main())
