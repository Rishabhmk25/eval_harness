"""Prepare and verify sanitized public bundles for cb-16k-02 and mf-16k-01."""

from __future__ import annotations

import argparse
import hashlib
import json
from collections import Counter
from pathlib import Path
from statistics import median
from typing import Any

from harness.analysis.statistics import bootstrap
from harness.artifacts import load_record
from harness.budgets import AdmissionJournal
from harness.planner import plan_experiment

STUDIES: dict[str, dict[str, Any]] = {
    "call_budget": {
        "run_id": "cb-16k-02",
        "experiment": "experiments/call_budget.yaml",
        "out_dir": Path("results/call_budget"),
        "arm_a": "react",
        "arm_b": "react_budget",
        "expected_trials": 60,
        "expected_tasks": 10,
        "expected_digest": "2f30d49ccacc82a3d5c5ccb095c62aed89ed7fe7f9ca39258670928b3b318b71",
    },
    "multifile": {
        "run_id": "mf-16k-01",
        "experiment": "experiments/multifile.yaml",
        "out_dir": Path("results/multifile"),
        "arm_a": "react",
        "arm_b": "direct",
        "expected_trials": 30,
        "expected_tasks": 5,
        "expected_digest": "b4d56b5a144505e98a3421280fae672315ffb96950c6410d741a025a9792a054",
    },
}


def _require(condition: bool, message: str) -> None:
    if not condition:
        raise ValueError(message)


def _sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _extract_study(key: str) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    cfg = STUDIES[key]
    run_id = cfg["run_id"]
    run_dir = Path("runs") / run_id
    plan = plan_experiment(Path(cfg["experiment"]))
    journal = AdmissionJournal(run_dir, plan.policy, resume=True)
    _require(not journal.holds and not journal.identity_mismatch, f"Unresolved holds in {run_id}")

    # Map attempt_key -> (settled_requests, settled_tokens) from admission.jsonl.
    adm_reqs: Counter[str] = Counter()
    adm_toks: Counter[str] = Counter()
    for line in (run_dir / "admission.jsonl").read_text(encoding="utf-8").splitlines():
        if not line.strip():
            continue
        ev = json.loads(line)
        if ev.get("action") == "settle":
            ak = ev.get("attempt_key", "")
            adm_reqs[ak] += 1
            tokens = ev.get("tokens")
            if isinstance(tokens, int):
                adm_toks[ak] += tokens

    manifest = json.loads((run_dir / "manifest.json").read_text(encoding="utf-8"))
    source_digest = manifest.get("metadata", {}).get("source_digest")

    rows: list[dict[str, Any]] = []
    for rec_path in sorted((run_dir / "trials").rglob("record.json")):
        record = load_record(rec_path.parent)
        _require(record is not None, f"Incomplete record at {rec_path.parent}")
        assert record is not None
        ident = record.identity
        arm = ident["arm_id"]
        task = ident["task_key"]
        repeat = ident["repeat"]
        ak = f"{run_id}/{arm}/{task}/{repeat}/attempt-{ident['attempt_number']}"

        tdir = rec_path.parent
        events = [
            json.loads(line)
            for line in (tdir / "events.jsonl").read_text(encoding="utf-8").splitlines()
            if line.strip()
        ]
        budget_notices = sum(1 for e in events if e.get("kind") == "budget_notice")
        final_call_warnings = sum(
            1
            for e in events
            if e.get("kind") == "budget_notice"
            and "1 model call remaining" in (e.get("summary") or "")
        )

        # Read strictly numeric / enum metadata from response files (never text/code).
        prompt_tokens = 0
        completion_tokens = 0
        reasoning_values: list[int | None] = []
        finish_reasons: list[str | None] = []
        output_limits: list[int | None] = []
        empty_content: bool | None = None
        returned_models: set[str] = set()
        revisions_present = 0
        full_reasoning_truncations = 0
        resp_paths = sorted((tdir / "responses").glob("*.json"))
        for sp in resp_paths:
            payload = json.loads(sp.read_text(encoding="utf-8"))
            reply = payload["reply"]
            usage = reply.get("usage") or {}
            ev = reply.get("evidence") or {}
            msg = reply.get("message") or {}
            pt = usage.get("prompt_tokens")
            ct = usage.get("completion_tokens")
            if isinstance(pt, int):
                prompt_tokens += pt
            if isinstance(ct, int):
                completion_tokens += ct
            rt = ev.get("reasoning_tokens")
            reasoning_values.append(rt if isinstance(rt, int) else None)
            fin = ev.get("finish_reason")
            finish_reasons.append(fin if isinstance(fin, str) else None)
            ol = ev.get("output_limit")
            output_limits.append(ol if isinstance(ol, int) else None)
            if isinstance(ev.get("returned_model"), str):
                returned_models.add(ev["returned_model"])
            if ev.get("revision") is not None:
                revisions_present += 1
            if fin == "length" and isinstance(rt, int) and isinstance(ct, int) and rt == ct:
                full_reasoning_truncations += 1
            if arm == "direct":
                content = msg.get("content")
                empty_content = content is None or (isinstance(content, str) and not content.strip())

        reasoning_tokens: int | None = (
            sum(v for v in reasoning_values if v is not None)
            if reasoning_values and all(v is not None for v in reasoning_values)
            else None
        )
        res = record.result
        model_calls = res.usage.model_calls if res is not None else len(resp_paths)
        active_s = record.durations.get("active_s")
        active_ms = round(active_s * 1000) if isinstance(active_s, (int, float)) else None

        row: dict[str, Any] = {
            "arm": arm,
            "task": task,
            "repeat": repeat,
            "outcome": record.outcome,
            "reason": record.reason_code,
            "correct": record.correctness,
            "within_budget": record.within_budget,
            "model_calls": model_calls,
            "requests": adm_reqs.get(ak, len(resp_paths)),
            "prompt_tokens": prompt_tokens,
            "completion_tokens": completion_tokens,
            "reasoning_tokens": reasoning_tokens,
            "active_ms": active_ms,
            "full_reasoning_truncations": full_reasoning_truncations,
        }
        if key == "call_budget":
            row["budget_notices"] = budget_notices
            row["final_call_warnings"] = final_call_warnings
        if arm == "direct":
            row["empty"] = empty_content
            row["finish"] = finish_reasons[-1] if finish_reasons else None
            row["output_limit"] = output_limits[-1] if output_limits else None
        rows.append(row)

    rows.sort(key=lambda r: (r["task"], r["repeat"], r["arm"]))
    _require(len(rows) == cfg["expected_trials"], f"Expected {cfg['expected_trials']} rows")

    meta = {
        "run_id": run_id,
        "experiment": cfg["experiment"],
        "source_digest": source_digest,
        "provider_holds": len(journal.holds),
        "admission_requests": sum(adm_reqs.values()),
        "admission_tokens": sum(adm_toks.values()),
    }
    return rows, meta


def summarize(
    key: str,
    rows: list[dict[str, Any]],
    *,
    meta: dict[str, Any] | None = None,
) -> dict[str, Any]:
    cfg = STUDIES[key]
    arm_a, arm_b = cfg["arm_a"], cfg["arm_b"]
    tasks = sorted({r["task"] for r in rows})
    _require(len(tasks) == cfg["expected_tasks"], f"Expected {cfg['expected_tasks']} tasks")
    _require(len(rows) == cfg["expected_trials"], f"Expected {cfg['expected_trials']} rows")

    def arm_stats(arm: str) -> dict[str, Any]:
        sub = [r for r in rows if r["arm"] == arm]
        by_task = {
            t: [1.0 if r["outcome"] == "passed" else 0.0 for r in sub if r["task"] == t]
            for t in tasks
        }
        task_means = [sum(v) / len(v) * 100.0 for v in by_task.values()]
        est = bootstrap(task_means, samples=10000, seed=42)
        times = [r["active_ms"] for r in sub if isinstance(r["active_ms"], int)]
        reasons = Counter(r["reason"] for r in sub if r["outcome"] != "passed")
        out: dict[str, Any] = {
            "n": len(sub),
            "within_budget_passes": sum(1 for r in sub if r["outcome"] == "passed"),
            "graded_correct": sum(1 for r in sub if r["correct"] is True),
            "ungraded": sum(1 for r in sub if r["correct"] is None),
            "pass_rate_pct": {
                "estimate": round(est.mean, 4) if est.mean is not None else None,
                "interval": (
                    [round(est.interval[0], 4), round(est.interval[1], 4)]
                    if est.interval is not None
                    else None
                ),
            },
            "non_pass_reasons": dict(sorted(reasons.items())),
            "requests": sum(r["requests"] for r in sub),
            "prompt_tokens": sum(r["prompt_tokens"] for r in sub),
            "completion_tokens": sum(r["completion_tokens"] for r in sub),
            "total_tokens": sum(r["prompt_tokens"] + r["completion_tokens"] for r in sub),
            "median_active_ms": median(times) if times else None,
            "full_reasoning_truncations": sum(r["full_reasoning_truncations"] for r in sub),
        }
        if key == "call_budget":
            out["budget_notices"] = sum(r.get("budget_notices", 0) for r in sub)
            out["final_call_warnings"] = sum(r.get("final_call_warnings", 0) for r in sub)
        if arm == "direct":
            out["empty_replies"] = sum(1 for r in sub if r.get("empty") is True)
        return out

    # Paired difference: arm_b - arm_a.
    by_key = {(r["arm"], r["task"], r["repeat"]): r for r in rows}
    task_diffs: list[float] = []
    for t in tasks:
        repeats = sorted({r["repeat"] for r in rows if r["task"] == t})
        diffs = [
            (
                (1.0 if by_key[(arm_b, t, rep)]["outcome"] == "passed" else 0.0)
                - (1.0 if by_key[(arm_a, t, rep)]["outcome"] == "passed" else 0.0)
            )
            * 100.0
            for rep in repeats
        ]
        task_diffs.append(sum(diffs) / len(diffs))
    diff_est = bootstrap(task_diffs, samples=10000, seed=42)

    summary: dict[str, Any] = {
        "run_id": cfg["run_id"],
        "experiment": cfg["experiment"],
        "model_revision_verified": False,
        "unresolved_holds": 0,
        arm_a: arm_stats(arm_a),
        arm_b: arm_stats(arm_b),
        f"{arm_b}_minus_{arm_a}_pp": {
            "estimate": round(diff_est.mean, 4) if diff_est.mean is not None else None,
            "interval": (
                [round(diff_est.interval[0], 4), round(diff_est.interval[1], 4)]
                if diff_est.interval is not None
                else None
            ),
        },
        "total_requests": sum(r["requests"] for r in rows),
        "total_tokens": sum(r["prompt_tokens"] + r["completion_tokens"] for r in rows),
    }
    if meta and meta.get("source_digest"):
        summary["source_digest"] = meta["source_digest"]
    return summary


def prepare(key: str) -> None:
    cfg = STUDIES[key]
    rows, meta = _extract_study(key)
    out_dir: Path = cfg["out_dir"]
    out_dir.mkdir(parents=True, exist_ok=True)
    trials_bytes = (json.dumps(rows, indent=2) + "\n").encode("utf-8")
    (out_dir / "trials.json").write_bytes(trials_bytes)
    summary = summarize(key, rows, meta=meta)
    (out_dir / "summary.json").write_text(json.dumps(summary, indent=2) + "\n", encoding="utf-8")
    print(
        f"PREPARED {key} ({cfg['run_id']}): "
        f"sha256={_sha256_bytes(trials_bytes)} "
        f"rows={len(rows)} req={summary['total_requests']} tok={summary['total_tokens']}"
    )


def verify(key: str) -> None:
    cfg = STUDIES[key]
    out_dir: Path = cfg["out_dir"]
    trials_path = out_dir / "trials.json"
    summary_path = out_dir / "summary.json"
    raw = trials_path.read_bytes()
    actual_digest = _sha256_bytes(raw)
    if cfg["expected_digest"] is not None:
        _require(
            actual_digest == cfg["expected_digest"],
            f"Digest mismatch for {trials_path}: {actual_digest}",
        )
    rows = json.loads(raw.decode("utf-8"))
    saved = json.loads(summary_path.read_text(encoding="utf-8"))
    recomputed = summarize(key, rows, meta={"source_digest": saved.get("source_digest")})
    _require(recomputed == saved, f"Summary mismatch for {key}")
    print(f"VERIFIED {out_dir}: {len(rows)} trials, sha256={actual_digest[:12]}...")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--prepare", action="store_true", help="Extract from private runs/.")
    parser.add_argument("studies", nargs="*", default=list(STUDIES))
    args = parser.parse_args(argv)
    for key in args.studies:
        _require(key in STUDIES, f"Unknown study: {key}")
        if args.prepare:
            prepare(key)
        else:
            verify(key)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
