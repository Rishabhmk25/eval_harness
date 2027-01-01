"""File-defined task loading, path validation, and canonical digests (T1.2.3–T1.2.5)."""

from __future__ import annotations

import fnmatch
import hashlib
import json
from pathlib import Path
from typing import Any, cast

import yaml

from harness.types import SUPPORTED_SCORERS, VALID_SPLITS, Split, Task

_REQUIRED_FIELDS = frozenset({"id", "split", "prompt", "output_files", "scorer"})
_OPTIONAL_FIELDS = frozenset({"limits"})
_ALLOWED_FIELDS = _REQUIRED_FIELDS | _OPTIONAL_FIELDS

_RESERVED_COMPONENTS = frozenset({"hidden", "tests", ".git", ".pytest_cache"})
_RESERVED_BASENAMES = frozenset(
    {
        "conftest.py",
        "pytest.ini",
        ".pytest.ini",
        "pyproject.toml",
        "tox.ini",
        "setup.cfg",
        "sitecustomize.py",
        "usercustomize.py",
    }
)
_RESERVED_PATTERNS = ("test_*.py", "*_test.py")
_TASK_SUBDIRS = ("starter", "hidden", "solution", "incomplete")


class TaskValidationError(ValueError):
    """Raised when a task definition or pack violates section 2.3 rules."""


def validate_relative_posix_path(path: str) -> str:
    """Validate a canonical relative POSIX path without reserving test filenames."""
    if not isinstance(path, str) or not path:
        raise TaskValidationError(f"Invalid path {path!r}: must be a non-empty string")
    if "\x00" in path:
        raise TaskValidationError(f"Invalid path {path!r}: contains NUL byte")
    if "\\" in path:
        raise TaskValidationError(f"Invalid path {path!r}: backslashes are forbidden")
    if path.startswith("/"):
        raise TaskValidationError(f"Invalid path {path!r}: absolute paths are forbidden")
    parts = path.split("/")
    for part in parts:
        if part in ("", ".", ".."):
            raise TaskValidationError(f"Invalid path {path!r}: non-canonical component {part!r}")
    return path


def validate_output_path(path: str) -> str:
    """Validate a declared submission output path against section 2.3 reserved names."""
    canonical = validate_relative_posix_path(path)
    parts = canonical.split("/")
    for part in parts:
        if part in _RESERVED_COMPONENTS:
            raise TaskValidationError(
                f"Reserved path component {part!r} is forbidden in output path {canonical!r}"
            )
    basename = parts[-1]
    if basename in _RESERVED_BASENAMES or any(
        fnmatch.fnmatchcase(basename, pat) for pat in _RESERVED_PATTERNS
    ):
        raise TaskValidationError(
            f"Reserved filename {basename!r} is forbidden in output path {canonical!r}"
        )
    return canonical


def validate_output_files(raw: Any) -> tuple[str, ...]:
    """Validate declared ``output_files`` list including duplicates and collisions."""
    if not isinstance(raw, list):
        raise TaskValidationError("output_files must be a list of relative POSIX paths")
    seen: set[str] = set()
    prefixes: set[str] = set()
    validated: list[str] = []
    for item in raw:
        if not isinstance(item, str):
            raise TaskValidationError(f"output_files entry must be a string: {item!r}")
        canonical = validate_output_path(item)
        if canonical in seen:
            raise TaskValidationError(f"Duplicate output destination: {canonical!r}")
        parts = canonical.split("/")
        # File/directory collision: existing file is a directory prefix of new file.
        for i in range(1, len(parts)):
            prefix = "/".join(parts[:i])
            if prefix in seen:
                raise TaskValidationError(
                    f"Output path collision between file {prefix!r} and {canonical!r}"
                )
            prefixes.add(prefix)
        # File/directory collision: new file equals an existing directory prefix.
        if canonical in prefixes:
            raise TaskValidationError(
                f"Output path collision between directory and file {canonical!r}"
            )
        seen.add(canonical)
        validated.append(canonical)
    return tuple(validated)


def _hash_directory(root: Path) -> list[dict[str, str]]:
    """Return sorted ``[{path, sha256}, ...]`` for regular files under ``root``."""
    if root.is_symlink():
        raise TaskValidationError(f"Expected regular directory (not symlink): {root}")
    if not root.exists():
        return []
    if not root.is_dir():
        raise TaskValidationError(f"Expected regular directory (not symlink): {root}")
    entries: list[dict[str, str]] = []
    for path in sorted(root.rglob("*"), key=lambda p: p.relative_to(root).as_posix()):
        if path.is_symlink():
            raise TaskValidationError(f"Symlink forbidden inside task directory: {path}")
        if path.is_dir():
            continue
        if not path.is_file():
            raise TaskValidationError(f"Special file forbidden inside task directory: {path}")
        rel = validate_relative_posix_path(path.relative_to(root).as_posix())
        digest = hashlib.sha256(path.read_bytes()).hexdigest()
        entries.append({"path": rel, "sha256": digest})
    entries.sort(key=lambda item: item["path"])
    return entries


def _load_expected_tests(
    task_dir: Path,
    *,
    scorer: str,
    allow_draft: bool,
) -> tuple[str, ...] | None:
    expected_path = task_dir / "expected_tests.json"
    if expected_path.is_symlink():
        raise TaskValidationError(f"Symlink forbidden for expected_tests.json: {expected_path}")
    if not expected_path.exists():
        if scorer == "pytest" and not allow_draft:
            raise TaskValidationError(
                f"Missing expected_tests.json for non-draft pytest task: {task_dir}"
            )
        return None
    data = json.loads(expected_path.read_text(encoding="utf-8"))
    if not isinstance(data, list) or not data or not all(isinstance(x, str) and x for x in data):
        raise TaskValidationError(
            f"expected_tests.json must be a non-empty list of strings: {expected_path}"
        )
    return tuple(data)


def _canonical_sha256(payload: dict[str, Any]) -> str:
    encoded = json.dumps(payload, sort_keys=True, separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def load_task(task_dir: Path, *, allow_draft: bool = False) -> Task:
    """Load, validate, and hash a single file-defined task directory."""
    if task_dir.is_symlink() or not task_dir.is_dir():
        raise TaskValidationError(f"Task path must be a regular directory: {task_dir}")
    task_yaml = task_dir / "task.yaml"
    if task_yaml.is_symlink() or not task_yaml.is_file():
        raise TaskValidationError(f"Missing regular task.yaml in {task_dir}")

    raw = yaml.safe_load(task_yaml.read_text(encoding="utf-8"))
    if not isinstance(raw, dict):
        raise TaskValidationError(f"task.yaml must parse to a mapping: {task_yaml}")

    keys = set(raw.keys())
    missing = _REQUIRED_FIELDS - keys
    if missing:
        raise TaskValidationError(f"Missing required task fields {sorted(missing)} in {task_yaml}")
    unknown = keys - _ALLOWED_FIELDS
    if unknown:
        raise TaskValidationError(f"Unknown task fields {sorted(unknown)} in {task_yaml}")

    task_id = raw["id"]
    if not isinstance(task_id, str) or not task_id:
        raise TaskValidationError(f"Task id must be a non-empty string: {task_id!r}")
    if task_id != task_dir.name:
        raise TaskValidationError(
            f"Task id {task_id!r} does not match directory name {task_dir.name!r}"
        )

    split = raw["split"]
    if not isinstance(split, str) or split not in VALID_SPLITS:
        raise TaskValidationError(
            f"Invalid split {split!r}; expected one of {sorted(VALID_SPLITS)}"
        )

    prompt = raw["prompt"]
    if not isinstance(prompt, str) or not prompt.strip():
        raise TaskValidationError("Task prompt must be a non-empty string")

    scorer = raw["scorer"]
    if not isinstance(scorer, str) or scorer not in SUPPORTED_SCORERS:
        raise TaskValidationError(
            f"Unsupported scorer {scorer!r}; expected one of {sorted(SUPPORTED_SCORERS)}"
        )

    output_files = validate_output_files(raw["output_files"])
    limit_overrides = raw.get("limits")
    if limit_overrides is not None and not isinstance(limit_overrides, dict):
        raise TaskValidationError("Optional limits override must be a mapping")

    pack = task_dir.parent.name
    if not pack:
        raise TaskValidationError(f"Cannot determine pack name from {task_dir}")

    # Hash all task subdirectories and reject any symlinks or special files.
    tree_hashes: dict[str, list[dict[str, str]]] = {
        sub: _hash_directory(task_dir / sub) for sub in _TASK_SUBDIRS
    }
    expected_tests = _load_expected_tests(task_dir, scorer=scorer, allow_draft=allow_draft)

    content_payload: dict[str, Any] = {
        "prompt": prompt,
        "output_files": list(output_files),
        "scorer": scorer,
        "limits": limit_overrides,
        "files": tree_hashes,
        "expected_tests": list(expected_tests) if expected_tests is not None else None,
    }
    identity_payload: dict[str, Any] = {
        "pack": pack,
        "id": task_id,
        "split": split,
        **content_payload,
    }
    return Task(
        pack=pack,
        id=task_id,
        split=cast(Split, split),
        prompt=prompt,
        output_files=output_files,
        scorer=scorer,
        task_digest=_canonical_sha256(identity_payload),
        content_digest=_canonical_sha256(content_payload),
        limit_overrides=limit_overrides,
        expected_tests=expected_tests,
        is_draft=(scorer == "pytest" and expected_tests is None),
    )


def load_pack(pack_dir: Path, *, allow_draft: bool = False) -> list[Task]:
    """Load all tasks in a pack directory sorted deterministically by ``task_key``."""
    if not pack_dir.is_dir():
        raise TaskValidationError(f"Pack directory does not exist: {pack_dir}")
    tasks: list[Task] = []
    seen_keys: set[str] = set()
    for entry in sorted(pack_dir.iterdir(), key=lambda p: p.name):
        if entry.name.startswith("."):
            continue
        if entry.is_symlink():
            raise TaskValidationError(f"Symlink forbidden inside pack directory: {entry}")
        if not entry.is_dir():
            continue
        task = load_task(entry, allow_draft=allow_draft)
        if task.task_key in seen_keys:
            raise TaskValidationError(f"Duplicate task key: {task.task_key}")
        seen_keys.add(task.task_key)
        tasks.append(task)
    tasks.sort(key=lambda t: t.task_key)
    return tasks
