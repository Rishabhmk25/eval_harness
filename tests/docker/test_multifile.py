"""Check that applying either reference file alone leaves a failing task."""

import uuid
from pathlib import Path

import pytest

from harness.sandbox import ContainerConfig, ContainerSandbox, ResourceLabels
from harness.scorers.coding import assemble_grader, invoke_grader, verify_grader
from harness.tasks import load_pack
from harness.types import Submission

PACK = Path("tasks/multifile")


@pytest.mark.docker
@pytest.mark.parametrize("task", load_pack(PACK), ids=lambda task: task.id)
def test_each_single_file_repair_is_insufficient(task):
    folder = PACK / task.id
    for fixed in task.output_files:
        files = {
            name: (folder / ("solution" if name == fixed else "starter") / name).read_text()
            for name in task.output_files
        }
        labels = ResourceLabels(run_id="partial-" + uuid.uuid4().hex, role="grader")
        with ContainerSandbox(ContainerConfig("eval-harness-grader:base", labels)) as grader:
            assemble_grader(task, folder, Submission(files), grader)
            grade = verify_grader(task, grader, invoke_grader(grader))
        assert grade.evidence["inventory_matches"]
        assert grade.correctness is False and grade.reason == "tests_failed"
