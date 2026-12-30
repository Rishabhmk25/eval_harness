"""Unit tests for the optional T3.4 HumanEval importer on a pinned synthetic fixture."""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

from harness.tasks import load_task
from scripts.import_humaneval import import_humaneval


def _write_fixture(path: Path, count: int = 25) -> None:
    lines = []
    for i in range(count):
        fn = f"add_{i}"
        lines.append(
            json.dumps(
                {
                    "task_id": f"HumanEval/{i}",
                    "entry_point": fn,
                    "prompt": f"def {fn}(x: int) -> int:\n    \"\"\"Return x + {i}.\"\"\"\n",
                    "canonical_solution": f"    return x + {i}\n",
                    "test": (
                        "def check(candidate):\n"
                        f"    assert candidate(0) == {i}\n"
                        f"    assert candidate(5) == {5 + i}\n"
                    ),
                }
            )
        )
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")


def test_humaneval_selection_is_reproducible_and_converts_controls(tmp_path: Path) -> None:
    fixture = tmp_path / "humaneval.jsonl"
    _write_fixture(fixture, count=25)

    out1 = tmp_path / "out1"
    out2 = tmp_path / "out2"
    m1 = import_humaneval(fixture, out1, revision="pinned-v1", count=20, seed=42)
    m2 = import_humaneval(fixture, out2, revision="pinned-v1", count=20, seed=42)
    assert m1["selected_ids"] == m2["selected_ids"]
    assert m1["sha256"] == m2["sha256"]
    assert len(m1["selected_ids"]) == 20

    # Verify one converted task loads cleanly as a draft task.
    sample_dir = Path(m1["task_dirs"][0])
    task = load_task(sample_dir, allow_draft=True)
    assert task.output_files == ("solution.py",)

    # Verify reference passes and starter fails with NotImplementedError for the sample.
    ref_proc = subprocess.run(
        [sys.executable, "-m", "pytest", "-q", str(sample_dir / "hidden" / "test_solution.py")],
        env={"PYTHONPATH": str(sample_dir / "solution")},
        capture_output=True,
        text=True,
        check=False,
    )
    assert ref_proc.returncode == 0, ref_proc.stdout + ref_proc.stderr

    stub_proc = subprocess.run(
        [sys.executable, "-m", "pytest", "-q", str(sample_dir / "hidden" / "test_solution.py")],
        env={"PYTHONPATH": str(sample_dir / "starter")},
        capture_output=True,
        text=True,
        check=False,
    )
    assert stub_proc.returncode != 0
