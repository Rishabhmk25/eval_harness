# Multi-file repairs · reviewed data (`mf-16k-01`)

Live 30-trial evaluation on the five two-module [multi-file tasks](../../tasks/multifile/) (`3` repeats each, `react` vs `direct`, Cerebras `qwen-3.8-27b`, temperature `0`, `max_output_tokens: 16384`, `max_model_calls: 10`, `max_tokens: 30000`, `schedule_seed: 42`).

See the [benchmark report](../../BENCHMARKS.md#multi-file-repairs) and [experiment plan](../../experiments/multifile.yaml).

## Files

- [trials.json](trials.json) — 30 sanitized rows (one per scheduled trial). No raw model replies, submitted files, grader logs, secrets, or local paths.
- [summary.json](summary.json) — recalculated pass rates, non-pass reasons, reasoning-truncation counts, token totals, and active time.

## Accounting note

- `trials.json` sums completed `responses/*.json` saved per trial (`91` requests, `589,649` tokens).
- The run's private `admission.jsonl` (provider journal) settled `96` requests and `655,025` tokens with `0` open holds. The difference (`5` requests, `65,376` tokens) reflects the `11` ReAct trials halted at the `30,000`-token ceiling.
- All `19` graded trials (`15` Direct + `4` ReAct) matched their saved verdicts when regraded in fresh Docker containers via [regrade_outputs.py](../../scripts/regrade_outputs.py).
- Model revision was unverified (`revision: None` on all provider responses).

## Verify

```bash
make verify-results
```

Runs `uv run python -m scripts.publish_followups`, checking the pinned SHA-256 digest of `trials.json` and recomputing every field in `summary.json` offline.
