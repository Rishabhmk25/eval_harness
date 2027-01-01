"""Pack validation and repeatability verification (T3.2)."""

from __future__ import annotations

import json
import uuid
from dataclasses import dataclass
from pathlib import Path
from xml.etree import ElementTree as ET

from harness.sandbox import ContainerConfig, ContainerSandbox, ResourceLabels
from harness.scorers.coding import (
    DEFAULT_GRADE_TIMEOUT_S,
    _read_regular_tree,
    assemble_grader,
    invoke_grader,
    verify_report,
)
from harness.scorers.tools import ToolSession
from harness.tasks import load_pack, load_task
from harness.types import Submission, Task


class PackValidationError(RuntimeError):
    """Raised when a task pack fails control validation or repeatability checks."""


@dataclass(frozen=True)
class TaskControlResult:
    task_key: str
    task_digest: str
    expected_tests: tuple[str, ...]
    reference_passed: bool
    starter_failed: bool
    incomplete_failed: bool


def _extract_test_ids(xml_bytes: bytes) -> tuple[str, ...]:
    root = ET.fromstring(xml_bytes.decode("utf-8"))
    cases = root.findall(".//testcase")
    ids = tuple(f"{c.attrib['classname']}::{c.attrib['name']}" for c in cases)
    if not ids:
        raise PackValidationError("Grader XML report contained zero test cases")
    return ids


def _run_overlay(
    task: Task,
    task_dir: Path,
    overlay_dir: Path,
    *,
    timeout_s: float,
) -> tuple[tuple[str, ...], bool, str]:
    files = _read_regular_tree(overlay_dir)
    if not files:
        raise PackValidationError(f"Missing control overlay files in {overlay_dir}")
    declared = set(task.output_files)
    submission = Submission(files={k: v.decode("utf-8") for k, v in files.items() if k in declared})
    grader = ContainerSandbox(
        ContainerConfig(
            image="eval-harness-grader:base",
            labels=ResourceLabels(run_id=f"val-{uuid.uuid4().hex[:8]}", role="grader"),
        )
    )
    with grader:
        assemble_grader(task, task_dir, submission, grader)
        cmd_res = invoke_grader(grader, timeout_s=timeout_s)
        report = b"" if cmd_res.timed_out else grader.read_grade_report()
    ids = _extract_test_ids(report)
    # Build a synthetic task carrying the discovered IDs so verify_report enforces exact match.
    probe_task = Task(
        pack=task.pack,
        id=task.id,
        split=task.split,
        prompt=task.prompt,
        output_files=task.output_files,
        scorer=task.scorer,
        task_digest=task.task_digest,
        content_digest=task.content_digest,
        expected_tests=ids,
    )
    grade = verify_report(probe_task, cmd_res, report)
    return ids, grade.correctness is True, grade.reason


def validate_tool_controls(directory: Path) -> int:
    """Exercise each trusted trace on a new service with identical success claims."""
    spec = ToolSession(directory).spec
    if not spec["accepted"] or not spec["rejected"]:
        raise PackValidationError(f"Missing controls for {directory.name}")
    controls = [(calls, True) for calls in spec["accepted"]]
    controls.extend([(spec["rejected"], False), ([], False)])
    for calls, expected in controls:
        session = ToolSession(directory)
        for index, (name, args) in enumerate(calls):
            session.invoke_tool(str(index), name, args)
        if session.grade(spec["answer"]).correctness is not expected:
            raise PackValidationError(f"Unexpected tool control result for {directory.name}")
        wrong = "incorrect" if spec["answer"] != "incorrect" else "incorrect-alt"
        if session.grade(wrong).correctness:
            raise PackValidationError(f"Wrong answer accepted for {directory.name}")
    return len(controls)


def validate_task(
    task_dir: Path,
    *,
    timeout_s: float = DEFAULT_GRADE_TIMEOUT_S,
) -> TaskControlResult:
    """Run reference, starter, and incomplete overlays in separate fresh graders."""
    task = load_task(task_dir, allow_draft=True)
    ref_ids, ref_ok, ref_reason = _run_overlay(
        task, task_dir, task_dir / "solution", timeout_s=timeout_s
    )
    if not ref_ok:
        raise PackValidationError(f"Reference failed for {task.task_key}: {ref_reason}")

    stub_ids, stub_ok, _ = _run_overlay(task, task_dir, task_dir / "starter", timeout_s=timeout_s)
    if stub_ok:
        raise PackValidationError(f"Starter unexpectedly passed for {task.task_key}")
    if stub_ids != ref_ids:
        raise PackValidationError(
            f"Starter test inventory diverged from reference for {task.task_key}"
        )

    inc_dir = task_dir / "incomplete"
    inc_failed = True
    if inc_dir.is_dir():
        inc_ids, inc_ok, _ = _run_overlay(task, task_dir, inc_dir, timeout_s=timeout_s)
        if inc_ok:
            raise PackValidationError(f"Incomplete fix unexpectedly passed for {task.task_key}")
        if inc_ids != ref_ids:
            raise PackValidationError(
                f"Incomplete test inventory diverged from reference for {task.task_key}"
            )
        inc_failed = not inc_ok

    return TaskControlResult(
        task_key=task.task_key,
        task_digest=task.task_digest,
        expected_tests=ref_ids,
        reference_passed=ref_ok,
        starter_failed=not stub_ok,
        incomplete_failed=inc_failed,
    )


def validate_pack(
    pack_dir: Path,
    *,
    write_inventory: bool = False,
    repeat_check: bool = True,
    timeout_s: float = DEFAULT_GRADE_TIMEOUT_S,
) -> list[TaskControlResult]:
    """Validate every task in ``pack_dir`` twice and reject unstable inventories."""
    tasks = load_pack(pack_dir, allow_draft=True)
    results: list[TaskControlResult] = []
    for task in tasks:
        task_dir = pack_dir / task.id
        if task.scorer == "tools":
            validate_tool_controls(task_dir)
            results.append(TaskControlResult(task.task_key, task.task_digest, (), True, True, True))
            continue
        first = validate_task(task_dir, timeout_s=timeout_s)
        if repeat_check:
            second = validate_task(task_dir, timeout_s=timeout_s)
            if first.expected_tests != second.expected_tests:
                raise PackValidationError(f"Unstable test inventory detected for {task.task_key}")
            if first.task_digest != second.task_digest:
                raise PackValidationError(f"Unstable task digest detected for {task.task_key}")
        if write_inventory:
            (task_dir / "expected_tests.json").write_text(
                json.dumps(list(first.expected_tests), indent=2) + "\n",
                encoding="utf-8",
            )
            frozen = load_task(task_dir, allow_draft=False)
            first = TaskControlResult(
                task_key=first.task_key,
                task_digest=frozen.task_digest,
                expected_tests=first.expected_tests,
                reference_passed=first.reference_passed,
                starter_failed=first.starter_failed,
                incomplete_failed=first.incomplete_failed,
            )
        elif task.expected_tests and first.expected_tests != task.expected_tests:
            raise PackValidationError(
                f"Test inventory diverged from frozen expected_tests.json for {task.task_key}"
            )
        results.append(first)
    return results
