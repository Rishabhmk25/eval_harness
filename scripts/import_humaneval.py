"""Optional HumanEval dataset importer using a pinned local JSONL fixture (T3.4).

Public benchmarks must be reported separately from original coding packs.
"""

from __future__ import annotations

import argparse
import gzip
import hashlib
import json
import random
from collections.abc import Sequence
from pathlib import Path
from typing import Any


def dataset_checksum(path: Path) -> str:
    """Return the SHA-256 hex digest of a pinned HumanEval JSONL(.gz) file."""
    return hashlib.sha256(path.read_bytes()).hexdigest()


def load_humaneval_records(path: Path) -> list[dict[str, Any]]:
    """Load JSONL or JSONL.gz records sorted deterministically by ``task_id``."""
    opener = gzip.open if path.suffix == ".gz" else open
    records: list[dict[str, Any]] = []
    with opener(path, "rt", encoding="utf-8") as stream:
        for line in stream:
            stripped = line.strip()
            if not stripped:
                continue
            item = json.loads(stripped)
            if isinstance(item, dict) and "task_id" in item:
                records.append(item)
    records.sort(key=lambda r: str(r["task_id"]))
    return records


def select_records(
    records: Sequence[dict[str, Any]],
    *,
    count: int = 20,
    seed: int = 42,
) -> list[dict[str, Any]]:
    """Deterministically select ``count`` HumanEval records using ``seed``."""
    if count < 1 or count > len(records):
        raise ValueError(f"count must be in [1, {len(records)}], got {count}")
    ordered = sorted(records, key=lambda r: str(r["task_id"]))
    rng = random.Random(seed)
    chosen = rng.sample(ordered, count)
    chosen.sort(key=lambda r: str(r["task_id"]))
    return chosen


def convert_record(record: dict[str, Any], pack_dir: Path) -> Path:
    """Convert one HumanEval record into a file-defined task directory."""
    raw_id = str(record["task_id"]).replace("/", "_").lower()
    entry_point = str(record["entry_point"])
    prompt = str(record["prompt"])
    canonical_solution = str(record["canonical_solution"])
    test_code = str(record["test"])

    task_dir = pack_dir / raw_id
    for sub in ("starter", "hidden", "solution"):
        (task_dir / sub).mkdir(parents=True, exist_ok=True)

    yaml_prompt = (
        f"In solution.py implement {entry_point} matching the docstring in solution.py. "
        f"Source: HumanEval ({record['task_id']})."
    )
    (task_dir / "task.yaml").write_text(
        f"id: {raw_id}\n"
        "split: development\n"
        f"prompt: {json.dumps(yaml_prompt)}\n"
        "output_files: [solution.py]\n"
        "scorer: pytest\n",
        encoding="utf-8",
    )
    (task_dir / "starter" / "solution.py").write_text(
        prompt.rstrip("\n") + "\n    raise NotImplementedError\n",
        encoding="utf-8",
    )
    (task_dir / "solution" / "solution.py").write_text(
        prompt + canonical_solution,
        encoding="utf-8",
    )
    (task_dir / "hidden" / "test_solution.py").write_text(
        f"from solution import {entry_point}\n\n"
        + test_code.rstrip("\n")
        + f"\n\ndef test_humaneval_check() -> None:\n    check({entry_point})\n",
        encoding="utf-8",
    )
    return task_dir


def import_humaneval(
    dataset_path: Path,
    out_dir: Path,
    *,
    revision: str,
    count: int = 20,
    seed: int = 42,
) -> dict[str, Any]:
    """Select and convert ``count`` tasks and return selection provenance metadata."""
    checksum = dataset_checksum(dataset_path)
    records = load_humaneval_records(dataset_path)
    selected = select_records(records, count=count, seed=seed)
    converted = [str(convert_record(rec, out_dir)) for rec in selected]
    manifest = {
        "dataset": str(dataset_path.name),
        "revision": revision,
        "sha256": checksum,
        "seed": seed,
        "count": len(selected),
        "selected_ids": [str(rec["task_id"]) for rec in selected],
        "task_dirs": converted,
    }
    out_dir.mkdir(parents=True, exist_ok=True)
    (out_dir / "selection.json").write_text(
        json.dumps(manifest, indent=2) + "\n",
        encoding="utf-8",
    )
    return manifest


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Import a pinned HumanEval JSONL fixture.")
    parser.add_argument("--dataset", type=Path, required=True)
    parser.add_argument("--revision", required=True)
    parser.add_argument("--out-dir", type=Path, default=Path("tasks/humaneval"))
    parser.add_argument("--count", type=int, default=20)
    parser.add_argument("--seed", type=int, default=42)
    args = parser.parse_args(argv)
    manifest = import_humaneval(
        args.dataset,
        args.out_dir,
        revision=args.revision,
        count=args.count,
        seed=args.seed,
    )
    print(f"Imported {manifest['count']} tasks (sha256={manifest['sha256'][:12]})")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
