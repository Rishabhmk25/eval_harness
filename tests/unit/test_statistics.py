from dataclasses import replace

import pytest

from harness.analysis.diff import compare
from harness.analysis.statistics import ArmResults, bootstrap, percentile, summarize
from harness.recovery import History
from harness.types import Attempt


def arm(name, scores):
    trials = []
    for task, values in scores.items():
        for repeat, value in enumerate(values):
            outcomes = {"P": "passed", "F": "wrong_answer", "I": "infra_error"}
            attempts = () if value == "-" else (Attempt({}, outcome=outcomes[value]),)
            trials.append(History(name, task, f"digest-{task}", repeat, attempts))
    return ArmResults(name, "practice", "grader", tuple(trials))


def test_worked_example():
    a = arm("A", {"Cursor": "PF", "Cache": "PI", "Time": "FF"})
    b = arm("B", {"Cursor": "PP", "Cache": "FP", "Time": "FP"})
    assert summarize(a).score.mean == 0.5
    assert summarize(b).score.mean == pytest.approx(2 / 3)
    diff = compare(a, b)
    assert diff.task_differences_pp == {"Cursor": 50, "Cache": -100, "Time": 50}
    assert diff.difference_pp.mean == 0
    assert diff.difference_pp == bootstrap([-100, 50, 50])
    assert diff.pair_coverage == 5 / 6 and diff.provisional
    assert diff.dropped == {("Cache", 1): "A: infra_error"}
    assert diff.task_coverage == 1


def test_first_conclusive_coverage_and_all_infra():
    a = arm("A", {"X": "P", "Y": "I-"})
    first = replace(
        a.trials[0],
        attempts=(
            None,
            Attempt({}, outcome="infra_error"),
            Attempt({}, outcome="limit_exceeded", correctness=True),
            Attempt({}, outcome="passed"),
        ),
    )
    summary = summarize(replace(a, trials=(first, *a.trials[1:])))
    assert (summary.planned, summary.valid, summary.unresolved, summary.pending) == (3, 1, 1, 1)
    assert summary.missing_tasks == ("Y",)
    assert summary.outcomes["limit_exceeded"] == 1 and summary.outcomes["passed"] == 0
    assert summary.attempt_outcomes["infra_error"] == 2
    assert summary.attempt_outcomes["interrupted"] == 1
    assert summary.score.mean == 0
    unavailable = summarize(arm("B", {"X": "II"}))
    assert unavailable.unresolved == 2 and unavailable.valid == 0
    assert unavailable.score.mean is unavailable.score.interval is None
    assert unavailable.task_rates == {"X": None}


def test_percentile_and_constant_scores():
    assert percentile([0, 10, 20, 30], 0.025) == pytest.approx(0.75)
    assert percentile([0, 10, 20, 30], 0.975) == pytest.approx(29.25)
    assert bootstrap([0.0, 0.5, 1.0]) == bootstrap([0.0, 0.5, 1.0], seed=42, samples=10000)
    result = bootstrap([1.0] * 4)
    assert result.interval == (1, 1)
    assert "constant task values" in result.warnings and "small task set" in result.warnings


def test_empty_pairs_digest_repeat_and_grader_guards():
    a = arm("A", {"X": "P-"})
    b = arm("B", {"X": "-P"})
    result = compare(a, b)
    assert result.valid_pairs == 0 and result.difference_pp.mean is None
    assert result.difference_pp.interval is None
    with pytest.raises(ValueError, match="grader"):
        compare(a, replace(b, grader_digest="changed"))
    changed = replace(a.trials[0], task_digest="changed")
    assert compare(a, replace(b, trials=(changed,))).dropped["X", 0] == "changed task digest"
    renamed = replace(a.trials[0], task_key="Y")
    assert compare(a, replace(b, trials=(renamed,))).valid_pairs == 1


def test_unrounded_coverage_boundaries():
    complete = {str(i): "PPP" for i in range(10)}
    a = arm("A", complete)
    b = arm("B", {**complete, "9": "III"})
    result = compare(a, b)
    assert result.valid_pairs == 27 and result.matched_tasks == 9 and not result.provisional
    result = compare(a, arm("B", {**complete, "9": "III", "8": "PPI"}))
    assert result.valid_pairs == 26 and result.provisional
    # 8999/10000 rounds to 90.0% but remains below threshold.
    result = compare(arm("A", {"x": "P" * 10000}), arm("B", {"x": "P" * 8999 + "I" * 1001}))
    assert result.provisional and result.pair_coverage == 0.8999
    result = compare(arm("A", {"x": "P" * 20, "y": "P"}), arm("B", {"x": "P" * 20, "y": "-"}))
    assert result.pair_coverage > 0.90 and result.task_coverage == 0.5 and result.provisional
