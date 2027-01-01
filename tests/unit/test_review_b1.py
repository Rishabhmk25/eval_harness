import json
import time
from pathlib import Path

import pytest

from harness.artifacts import AttemptWriter
from harness.budgets import AdmissionJournal
from harness.cli import main
from harness.experiment import _config_hash
from harness.planner import plan_experiment
from harness.runner import AttemptIdentity
from harness.types import Attempt, Event
from scripts.review_b1 import prepare


def test_b1_private_review(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    for name in ("experiments", "tasks"):
        (tmp_path / name).symlink_to(Path(__file__).resolve().parents[2] / name)
    folder = tmp_path / "fixture"
    folder.mkdir()
    canary = "seeded-secret-42"
    private = next(Path("tasks/coding/atomic_export/hidden").rglob("*.py")).read_text()
    manifest = plan_experiment(Path("experiments/agents.yaml"))
    plan = manifest.to_dict()
    plan["metadata"] = {"grader_digest": "fixture", "env": {"key": canary}}
    plan["metadata"].update(
        provider={"name": "cerebras"},
        max_output_tokens=8192,
        images=dict.fromkeys(["react", "direct", "grader_image"], "sha256:" + "1" * 64),
    )
    journal = AdmissionJournal(folder, manifest.policy, resume=False)
    plan["run_id"] = folder.name
    plan["config_hash"] = _config_hash(plan)
    (folder / "manifest.json").write_text(json.dumps(plan))
    with pytest.raises(ValueError, match="Pending"):
        prepare(folder)
    for t in plan["trials"]:
        identity = AttemptIdentity(folder.name, t["arm_id"], t["task_key"], t["repeat"], 1)
        writer = AttemptWriter(tmp_path, identity, time.monotonic())
        tx = f"{canary}-{t['order_index']}"
        journal.reserve(tx, 10, identity.attempt_key)
        journal.settle(tx, 5)
        writer.event(
            Event(
                identity.attempt_key,
                0,
                0,
                "model_request",
                "adapter",
                call_id=canary,
                payload_ref=canary,
                summary=private,
            )
        )
        writer.event(Event(identity.attempt_key, 0, 0, canary, "adapter"))
        (writer.path / "requests" / "1.json").write_text(json.dumps({"secret": canary}))
        (writer.path / "responses" / "1.json").write_text(
            json.dumps({"choices": [{"message": {"content": canary}}]})
        )
        (writer.path / "outputs" / "raw.txt").write_text(private)
        writer.event(
            Event(
                identity.attempt_key,
                0,
                0,
                "tool_result",
                "adapter",
                summary=json.dumps(
                    {"stdout": [{"environment": {"Authorization": "Bearer " + canary}}]}
                ),
            )
        )
        writer.finish(
            Attempt(
                identity.to_dict(),
                config_hash=plan["config_hash"],
                outcome="passed",
                scorer_evidence={"nested": [{"hidden": private, "secret": canary}]},
            ),
            None,
        )
    command = ["export", folder.name, "--runs-dir", str(tmp_path)]
    assert main(command) == 0
    review = folder / "review"
    assert {p.name for p in review.iterdir()} == {
        "agents.md",
        "summary.json",
        "trace.json",
        "trials.json",
    }
    for file in review.iterdir():
        assert canary not in file.read_text() and private.strip() not in file.read_text()
    trials = json.loads((review / "trials.json").read_text())
    assert len(trials) == 60 and all(set(t) == {"task", "repeat", "arm", "outcome"} for t in trials)
    trace = json.loads((review / "trace.json").read_text())
    assert set(trace) == {"trial", "events"} and trace["trial"] in trials
    assert all(set(e) == {"seq", "kind"} for e in trace["events"])
    assert trace["events"][2] == {"seq": 3, "kind": "tool_result"}
    assert trace["events"][1] == {"seq": 2, "kind": "other"}
    summary = json.loads((review / "summary.json").read_text())
    assert set(summary) == {"react", "direct", "direct_minus_react"}
    for arm in ("react", "direct"):
        assert set(summary[arm]) == {"valid", "unresolved", "pass_rate"}
    pair = summary["direct_minus_react"]
    assert set(pair) == {
        "valid_pairs",
        "matched_tasks",
        "provisional",
        "difference_pp",
        "interval_pp",
    }
    assert pair["valid_pairs"] == 30

    (review / "unreviewed.txt").write_text(canary)
    original = (review / "trace.json").read_bytes()
    (review / "trace.json").write_text(canary)
    with pytest.raises(ValueError, match="Candidate changed"):
        prepare(folder, publish=True)
    assert not (tmp_path / "results/B1/fixture").exists()
    (review / "trace.json").write_bytes(original)
    assert main([*command, "--publish-reviewed"]) == 0
    published = Path("results/B1/fixture")

    assert {p.name for p in published.iterdir()} == {
        "agents.md",
        "trials.json",
        "trace.json",
        "summary.json",
    }
    for path in published.iterdir():
        assert canary not in path.read_text()
        assert path.read_bytes() == (review / path.name).read_bytes()
    with pytest.raises(FileExistsError):
        prepare(folder, publish=True)


@pytest.mark.parametrize("run_id", ["../other", "/absolute", "a/b", "..", ""])
def test_export_rejects_path_components(run_id, tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    assert main(["export", run_id]) == 1
    assert not Path("results").exists()


def test_export_error_keeps_private_fields_out_of_cli(tmp_path, monkeypatch, capsys):
    monkeypatch.chdir(tmp_path)
    folder = Path("runs/broken")
    folder.mkdir(parents=True)
    (folder / "manifest.json").write_text(
        '{"run_id":"broken","metadata":{"fixture":null},"config_hash":"seeded-secret-42"}'
    )
    assert main(["export", "broken"]) == 1
    assert "seeded-secret-42" not in capsys.readouterr().out
    assert not (folder / "review").exists()
