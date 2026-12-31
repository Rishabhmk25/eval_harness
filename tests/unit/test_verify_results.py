"""Unit tests for T9.2 independent results verification and negative control."""

from __future__ import annotations

import json
import shutil
from pathlib import Path

import pytest

from scripts.verify_results import DEFAULT_BUNDLE, VerificationError, verify_bundle


def test_untouched_copy_verifies_and_modified_record_fails(tmp_path: Path) -> None:
    copy_dir = tmp_path / "b1-copy"
    shutil.copytree(DEFAULT_BUNDLE, copy_dir)

    # Untouched copy passes cleanly.
    res = verify_bundle(copy_dir)
    assert res["react"]["valid"] == 30
    assert res["direct"]["valid"] == 30
    assert round(res["direct_minus_react"]["difference_pp"], 2) == -13.33

    # Alter a single record's outcome -> verification must fail loudly.
    trials_path = copy_dir / "trials.json"
    rows = json.loads(trials_path.read_text(encoding="utf-8"))
    for row in rows:
        if row["outcome"] == "passed":
            row["outcome"] = "wrong_answer"
            break
    trials_path.write_text(json.dumps(rows, indent=2) + "\n", encoding="utf-8")

    with pytest.raises(VerificationError, match="pass_rate"):
        verify_bundle(copy_dir)
