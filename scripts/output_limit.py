"""Reproduce the two B1 runs' diagnostic summaries without reading provider text."""

from __future__ import annotations

import argparse
import hashlib
import json
from collections import Counter
from pathlib import Path
from statistics import fmean, median

from harness.analysis.statistics import bootstrap
from harness.artifacts import load_record
from harness.budgets import AdmissionJournal
from harness.cache import digest
from harness.experiment import _config_hash
from harness.planner import plan_experiment
from harness.runner import AttemptIdentity
from scripts.verify_results import DEFAULT_BUNDLE

RUNS = {
    "b1-a7ee0bc3": "agents",
    "b1-16k-8cc3aaa4": "b1_16k",
}
PUBLIC = Path("results/output_limit")
REVIEWED = "6cd6be7c8115d8eca3af7f62d429830467709c1197b1bceb6f85f2c13f2198c9"


def require(condition, message):
    if not condition:
        raise ValueError(message)


def extract(run_id):
    """Private review only. Trial labels come from the plan. Never export free text."""
    folder = Path("runs") / run_id
    plan = plan_experiment(Path("experiments") / (RUNS[run_id] + ".yaml"))
    saved = json.loads((folder / "manifest.json").read_text())
    meta = saved["metadata"]
    require(
        saved["run_id"] == run_id and _config_hash(saved) == saved["config_hash"],
        "Invalid frozen manifest",
    )
    require(
        all(
            saved[key] == value
            for key, value in plan.to_dict().items()
            if key not in {"metadata", "config_hash"}
        ),
        "Plan mismatch",
    )
    cap = plan.metadata["max_output_tokens"]
    require(
        meta["fixture"] is None
        and meta["max_output_tokens"] == cap
        and meta["provider"]["name"] == "cerebras",
        "Expected the measured live run",
    )
    journal = AdmissionJournal(folder, plan.policy, resume=True)
    require(not journal.holds and not journal.identity_mismatch, "Unresolved provider charges")
    rows = []
    for trial in plan.trials:
        arm = trial.arm_id
        key = trial.task_key
        ident = AttemptIdentity(run_id, arm, key, trial.repeat, 1)
        path = Path("runs") / run_id / "trials" / arm / key / str(trial.repeat) / "attempt-1"
        record = load_record(path)
        require(
            record
            and record.identity == ident.to_dict()
            and record.config_hash == saved["config_hash"],
            "Incomplete or foreign record",
        )
        grade = json.loads((path / "grade.json").read_text())
        require(
            grade["correctness"] is record.correctness
            and grade["evidence"]["inventory_matches"]
            and type(record.correctness) is bool,
            "Unverified grade",
        )
        require(
            record.outcome in {"passed", "wrong_answer", "limit_exceeded"}
            and record.reason_code
            in {"passed", "max_model_calls", "missing_output", "tests_failed"},
            "Unexpected outcome, inspect privately",
        )
        usage = record.result.usage
        reasoning = []
        responses = path / "responses"
        require(len(list(responses.glob("*.json"))) == usage.model_calls, "Response count mismatch")
        for i in range(1, usage.model_calls + 1):
            entry = json.loads((responses / f"{i}.json").read_text())
            reply = entry["reply"]
            require(
                entry["attempt_key"] == ident.attempt_key
                and entry["index"] == i
                and entry["reply_digest"] == digest(reply),
                "Corrupt reply",
            )
            evidence = reply["evidence"]
            require(evidence["returned_model"] == plan.arms[0].model, "Unexpected model")
            if run_id != DEFAULT_BUNDLE.name:
                limit = evidence["output_limit"]
                require(type(limit) is int and 0 < limit <= cap, "Invalid output cap")
            count = evidence.get("reasoning_tokens")
            if count is not None:
                require(
                    type(count) is int and 0 <= count <= reply["usage"]["completion_tokens"],
                    "Invalid reasoning usage",
                )
                reasoning.append(count)
        task = next(t for t in plan.tasks if t.task_key == key)
        changed = any(
            (path / "outputs" / file).read_bytes()
            != (Path("tasks") / key / "starter" / file).read_bytes()
            for file in task.output_files
        )
        charges = [
            n for tx, n in journal.settled.items() if journal.attempts[tx] == ident.attempt_key
        ]
        require(
            len(charges) == usage.upstream_requests
            and sum(charges) == usage.prompt_tokens + usage.completion_tokens,
            "Usage mismatch",
        )
        require(
            record.within_budget is (record.outcome != "limit_exceeded"),
            "Inconsistent budget status",
        )
        row = {
            "task": key,
            "arm": arm,
            "repeat": trial.repeat,
            "outcome": record.outcome,
            "reason": record.reason_code,
            "correct": record.correctness,
            "changed": changed,
            "within_budget": record.within_budget,
            "requests": usage.upstream_requests,
            "prompt_tokens": usage.prompt_tokens,
            "completion_tokens": usage.completion_tokens,
            "reasoning_tokens": sum(reasoning) if len(reasoning) == usage.model_calls else None,
            "active_ms": round(record.durations["active_s"] * 1000),
        }
        if arm == "direct":
            require(
                usage.model_calls == 1 and evidence.get("output_limit", cap) == cap,
                "Unexpected Direct policy",
            )
            require(evidence.get("finish_reason") in (None, "stop", "length"), "Unknown finish")
            row.update(
                empty=not (reply["message"].get("content") or "").strip(),
                finish=evidence.get("finish_reason"),
                output_limit=evidence.get("output_limit"),
            )
        for field in ("requests", "prompt_tokens", "completion_tokens", "active_ms"):
            require(type(row[field]) is int and row[field] >= 0, "Invalid numeric field")
        rows.append(row)
    require(sum(r["requests"] for r in rows) == len(journal.settled), "Orphan charges")
    return rows


def estimate(values):
    result = bootstrap(values, samples=10_000, seed=42)
    return {"estimate": round(result.mean, 4), "interval": [round(v, 4) for v in result.interval]}


def summarize(run_id, rows):
    plan = plan_experiment(Path("experiments") / (RUNS[run_id] + ".yaml"))
    index = {(r["task"], r["repeat"], r["arm"]): r for r in rows}
    require(
        len(index) == len(rows) == 60
        and set(index) == {(t.task_key, t.repeat, t.arm_id) for t in plan.trials},
        "Incomplete schedule",
    )
    if run_id == DEFAULT_BUNDLE.name:
        for original in json.loads((DEFAULT_BUNDLE / "trials.json").read_text()):
            row = index[original["task"], original["repeat"], original["arm"]]
            require(row["outcome"] == original["outcome"], "Historical outcome changed")
    tasks = sorted({t.task_key for t in plan.trials})
    result = {"max_output_tokens": plan.metadata["max_output_tokens"]}
    task_scores = {}
    for arm in ("react", "direct"):
        selected = [r for r in rows if r["arm"] == arm]
        rates = [fmean(index[t, i, arm]["outcome"] == "passed" for i in range(3)) for t in tasks]
        task_scores[arm] = rates
        result[arm] = {
            "within_budget_passes": sum(r["outcome"] == "passed" for r in selected),
            "graded_correct": sum(r["correct"] for r in selected),
            "correct_at_call_limit": sum(
                r["correct"] and r["reason"] == "max_model_calls" for r in selected
            ),
            "pass_rate_pct": estimate([100 * v for v in rates]),
            "requests": sum(r["requests"] for r in selected),
            "tokens": sum(r["prompt_tokens"] + r["completion_tokens"] for r in selected),
            "median_active_ms": median(r["active_ms"] for r in selected),
        }
    result["direct_minus_react_pp"] = estimate(
        [100 * (b - a) for a, b in zip(task_scores["react"], task_scores["direct"], strict=True)]
    )
    direct = [r for r in rows if r["arm"] == "direct"]
    empty = [r for r in direct if r["empty"]]
    result["direct_diagnostics"] = {
        "empty": sum(r["empty"] for r in direct),
        "finish_counts": dict(Counter(r["finish"] or "unrecorded" for r in direct)),
        "empty_with_all_completion_tokens_used_for_reasoning": (
            sum(r["reasoning_tokens"] == r["completion_tokens"] for r in empty)
            if all(r["reasoning_tokens"] is not None for r in empty)
            else None
        ),
        "correct_above_8192": sum(r["correct"] and r["completion_tokens"] > 8192 for r in direct),
    }
    return result


def outcome_chart(summary):
    """Each square represents one trial, grouped by its outcome."""
    colors = ["#5de1b4", "#ffcd75", "#ff9584"]
    rows = [
        '<svg xmlns="http://www.w3.org/2000/svg" width="900" height="314" '
        'viewBox="0 0 900 314" role="img" aria-labelledby="heading">',
        '<title id="heading">Trial outcomes at two output limits</title>',
        '<rect width="900" height="314" rx="15" fill="#112a32"/>',
        '<g font-family="DejaVu Sans, sans-serif" fill="#f5fbfa">',
        '<text x="32" y="41" font-size="23" font-weight="700">What happened in 30 trials?</text>',
        '<text x="864" y="39" text-anchor="end" font-size="15" fill="#c9dcdf">'
        "One square per trial, grouped by outcome</text>",
    ]
    for x, title, color in zip(
        [32, 270, 593],
        ["Within-budget pass", "Correct files at call limit", "No answer returned"],
        colors,
        strict=True,
    ):
        rows.append(f'<rect x="{x}" y="64" width="15" height="15" rx="3" fill="{color}"/>')
        rows.append(f'<text x="{x + 24}" y="78" font-size="16">{title}</text>')
    for n, run in enumerate(RUNS):
        report = summary[run]
        cap = report["max_output_tokens"]
        y = 121 + n * 102
        rows.append(f'<text x="32" y="{y + 12}" font-size="19" font-weight="700">{cap:,}</text>')
        rows.append(f'<text x="32" y="{y + 33}" font-size="14" fill="#c9dcdf">token cap</text>')
        for arm, name in (("react", "ReAct"), ("direct", "Direct")):
            stats = report[arm]
            passed = stats["within_budget_passes"]
            limits = stats["correct_at_call_limit"]
            empty = report["direct_diagnostics"]["empty"] if arm == "direct" else 0
            require(passed + limits + empty == 30, "Unrepresented outcome in chart")
            rows.append(f'<text x="157" y="{y + 6}" font-size="17">{name}</text>')
            for i in range(30):
                color = colors[0 if i < passed else 1 if i < passed + limits else 2]
                rows.append(
                    f'<rect x="{232 + 18 * i}" y="{y - 9}" width="14" height="17" '
                    f'rx="3" fill="{color}"/>'
                )
            rows.append(
                f'<text x="864" y="{y + 6}" font-size="16" text-anchor="end">{passed} / 30</text>'
            )
            y += 37
    return "\n".join([*rows, "</g>", "</svg>", ""])


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--prepare", action="store_true", help="Write private review files only")
    args = parser.parse_args()
    if args.prepare:
        data = {run: extract(run) for run in RUNS}
        summary = {run: summarize(run, rows) for run, rows in data.items()}
        target = Path("runs") / list(RUNS)[-1] / "review_limits"
        target.mkdir(exist_ok=False)
        for name, payload in [("trials", data), ("summary", summary)]:
            (target / (name + ".json")).write_text(
                json.dumps(payload, indent=2, allow_nan=False) + "\n"
            )
        (target / "outcomes.svg").write_text(outcome_chart(summary))
        print(target)
        return
    raw = (PUBLIC / "trials.json").read_bytes()
    require(hashlib.sha256(raw).hexdigest() == REVIEWED, "Review digest mismatch")
    data = json.loads(raw)
    require(set(data) == set(RUNS), "Unexpected runs")
    actual = {run: summarize(run, rows) for run, rows in data.items()}
    require(
        digest(actual) == digest(json.loads((PUBLIC / "summary.json").read_text())),
        "Output limit summary mismatch",
    )
    require((PUBLIC / "outcomes.svg").read_text() == outcome_chart(actual), "Chart mismatch")
    print("Verified 120 trials across both output limits")


if __name__ == "__main__":
    main()
