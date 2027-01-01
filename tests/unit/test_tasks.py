"""Unit tests for T1.2.3–T1.2.5 task loading, path validation, and digests."""

from __future__ import annotations

import json
import os
from pathlib import Path

import pytest

from harness.tasks import (
    TaskValidationError,
    load_pack,
    load_task,
    validate_output_files,
)


def _write_task(
    pack_dir: Path,
    task_id: str,
    *,
    split: str = "practice",
    scorer: str = "pytest",
    output_files: list[str] | None = None,
    hidden_content: str = "def test_a(): assert True\n",
    expected_tests: list[str] | None = None,
    extra_yaml: str = "",
) -> Path:
    task_dir = pack_dir / task_id
    (task_dir / "starter").mkdir(parents=True)
    (task_dir / "hidden").mkdir(parents=True)
    (task_dir / "solution").mkdir(parents=True)
    outputs = output_files if output_files is not None else ["solution.py"]
    (task_dir / "task.yaml").write_text(
        f"id: {task_id}\n"
        f"split: {split}\n"
        "prompt: Solve the task.\n"
        f"output_files: {json.dumps(outputs)}\n"
        f"scorer: {scorer}\n"
        f"{extra_yaml}",
        encoding="utf-8",
    )
    (task_dir / "starter" / "solution.py").write_text("x = 1\n", encoding="utf-8")
    (task_dir / "solution" / "solution.py").write_text("x = 2\n", encoding="utf-8")
    (task_dir / "hidden" / "test_solution.py").write_text(hidden_content, encoding="utf-8")
    if expected_tests is not None:
        (task_dir / "expected_tests.json").write_text(
            json.dumps(expected_tests), encoding="utf-8"
        )
    return task_dir


def test_load_single_task_and_reject_invalid_split_or_fields(tmp_path: Path) -> None:
    pack = tmp_path / "practice"
    tdir = _write_task(pack, "alpha", expected_tests=["test_solution.py::test_a"])
    task = load_task(tdir)
    assert task.task_key == "practice/alpha"
    assert task.split == "practice"
    assert task.is_draft is False

    bad_split = _write_task(pack, "bad_split", split="validation", expected_tests=["t::a"])
    with pytest.raises(TaskValidationError, match="split"):
        load_task(bad_split)

    bad_field = _write_task(pack, "extra", extra_yaml="unknown: 123\n", expected_tests=["t::a"])
    with pytest.raises(TaskValidationError, match="Unknown"):
        load_task(bad_field)

    bad_scorer = _write_task(pack, "scorer", scorer="llm_judge", expected_tests=["t::a"])
    with pytest.raises(TaskValidationError, match="scorer"):
        load_task(bad_scorer)


def test_directory_id_mismatch_and_missing_expected_tests(tmp_path: Path) -> None:
    pack = tmp_path / "practice"
    tdir = _write_task(pack, "alpha")
    with pytest.raises(TaskValidationError, match="expected_tests.json"):
        load_task(tdir, allow_draft=False)

    draft = load_task(tdir, allow_draft=True)
    assert draft.is_draft is True

    wrong_dir = pack / "renamed"
    tdir.rename(wrong_dir)
    with pytest.raises(TaskValidationError, match="does not match directory"):
        load_task(wrong_dir, allow_draft=True)


@pytest.mark.parametrize(
    "bad_paths",
    [
        ["/abs/solution.py"],
        ["a\\b.py"],
        ["../solution.py"],
        ["a//b.py"],
        ["./solution.py"],
        ["hidden/solution.py"],
        ["pkg/tests/solution.py"],
        ["pkg/conftest.py"],
        ["pkg/pytest.ini"],
        ["pkg/pyproject.toml"],
        ["pkg/sitecustomize.py"],
        ["pkg/usercustomize.py"],
        ["pkg/test_helper.py"],
        ["pkg/helper_test.py"],
        ["solution.py", "solution.py"],
        ["a", "a/b.py"],
        ["a/b.py", "a"],
    ],
)
def test_validate_output_files_rejects_reserved_and_invalid_paths(bad_paths: list[str]) -> None:
    with pytest.raises(TaskValidationError):
        validate_output_files(bad_paths)


def test_starter_public_tests_allowed_while_symlinks_rejected(tmp_path: Path) -> None:
    pack = tmp_path / "coding"
    tdir = _write_task(
        pack, "cursor", output_files=["pagination.py"], expected_tests=["t::a"]
    )
    # Trusted starter tests must remain valid.
    (tdir / "starter" / "test_public.py").write_text("def test_pub(): pass\n", encoding="utf-8")
    assert load_task(tdir).output_files == ("pagination.py",)

    os.symlink(tdir / "starter" / "solution.py", tdir / "starter" / "link.py")
    with pytest.raises(TaskValidationError, match="Symlink"):
        load_task(tdir)


def test_pack_ordering_and_digests(tmp_path: Path) -> None:
    pack = tmp_path / "coding"
    _write_task(pack, "zeta", expected_tests=["t::a"])
    _write_task(pack, "alpha", expected_tests=["t::a"])
    tasks = load_pack(pack)
    assert [t.task_key for t in tasks] == ["coding/alpha", "coding/zeta"]

    alpha_dir = pack / "alpha"
    original = load_task(alpha_dir)

    # Editing one hidden assertion changes both task_digest and content_digest.
    (alpha_dir / "hidden" / "test_solution.py").write_text(
        "def test_a(): assert 1 == 1\n", encoding="utf-8"
    )
    changed = load_task(alpha_dir)
    assert changed.task_digest != original.task_digest
    assert changed.content_digest != original.content_digest

    # Same content under a different ID/split shares content_digest, differs in task_digest.
    other_pack = tmp_path / "heldout_pack"
    clone_dir = _write_task(
        other_pack,
        "alpha_copy",
        split="heldout",
        hidden_content="def test_a(): assert 1 == 1\n",
        expected_tests=["t::a"],
    )
    clone = load_task(clone_dir)
    assert clone.content_digest == changed.content_digest
    assert clone.task_digest != changed.task_digest
