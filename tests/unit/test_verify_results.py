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


@pytest.mark.parametrize(
    "change", ["arm", "outcome", "repeat", "provisional", "trace", "card", "extra"]
)
def test_verification_refuses_inconsistent_evidence(tmp_path, change):
    folder = tmp_path / "copy"
    shutil.copytree(DEFAULT_BUNDLE, folder)
    path = folder / "trials.json"
    rows = json.loads(path.read_text())
    if change == "arm":
        rows.append(dict(rows[0], arm="other"))
    elif change == "outcome":
        next(row for row in rows if row["outcome"] == "wrong_answer")["outcome"] = "typo"
    elif change == "repeat":
        for row in rows:
            if row["task"] == rows[0]["task"] and row["repeat"] == 0:
                row["repeat"] = 99
    elif change == "extra":
        rows[0]["private"] = "secret"
    elif change == "provisional":
        summary = folder / "summary.json"
        obj = json.loads(summary.read_text())
        obj["direct_minus_react"]["provisional"] = True
        summary.write_text(json.dumps(obj))
    elif change == "card":
        (folder / "agents.md").write_text("changed")
    elif change == "trace":
        (folder / "trace.json").unlink()
    if change in ("arm", "outcome", "repeat", "extra"):
        path.write_text(json.dumps(rows))
    with pytest.raises(VerificationError):
        verify_bundle(folder)
