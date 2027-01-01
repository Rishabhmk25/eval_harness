from pathlib import Path

import yaml

from harness.planner import plan_experiment
from harness.tasks import load_pack


def test_output_cap_followup_changes_only_cap_and_name():
    baseline = yaml.safe_load(Path("experiments/agents.yaml").read_text())
    followup = yaml.safe_load(Path("experiments/b1_16k.yaml").read_text())
    assert baseline["max_output_tokens"] == 8192
    assert followup == {**baseline, "name": "b1_16k", "max_output_tokens": 16384}
    old = plan_experiment(Path("experiments/agents.yaml"))
    new = plan_experiment(Path("experiments/b1_16k.yaml"))
    assert old.trials == new.trials and len(new.trials) == 60
    assert old.config_hash != new.config_hash


def test_multifile_pack_is_distinct_and_requires_coordinated_outputs():
    pack = Path("tasks/multifile")
    tasks = load_pack(pack)
    plan = plan_experiment(Path("experiments/multifile.yaml"))
    assert len(tasks) == 5 and len(plan.trials) == 30
    assert {t.task_key for t in tasks} == {t.task_key for t in plan.trials}
    for task in tasks:
        folder = pack / task.id
        assert len(task.output_files) == 2 and len(task.expected_tests) >= 4
        for filename in task.output_files:
            assert (folder / "starter" / filename).read_bytes() != (
                folder / "solution" / filename
            ).read_bytes()
            assert (folder / "incomplete" / filename).is_file()


def test_diagnostics_preserve_primary_outcomes_and_missing_reasoning_usage():
    import json

    from scripts.output_limit import PUBLIC, RUNS, summarize

    data = json.loads((PUBLIC / "trials.json").read_text())
    original, followup = RUNS
    stats = summarize(original, data[original])
    assert stats["react"]["within_budget_passes"] == 22
    assert stats["react"]["correct_at_call_limit"] == 8
    assert stats["react"]["graded_correct"] == 30
    field = "empty_with_all_completion_tokens_used_for_reasoning"
    assert stats["direct_diagnostics"][field] is None
    assert summarize(followup, data[followup])["direct_diagnostics"][field] == 6
