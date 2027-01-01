# Call-budget visibility ablation · reviewed data (`cb-16k-02`)

Controlled 60-trial comparison isolating `call_budget_notice` on the ten `coding/` development tasks (`3` repeats each, Cerebras `qwen-3.8-27b`, temperature `0`, `max_output_tokens: 16384`, `max_model_calls: 10`, `max_tokens: 30000`, `schedule_seed: 42`).

See the [benchmark report](../../BENCHMARKS.md#call-budget-visibility-ablation) and [experiment protocol](../../experiments/call_budget.md).

## Files

- [trials.json](trials.json) — 60 sanitized rows (one per scheduled trial). No raw model replies, submitted files, grader logs, secrets, or local paths.
- [summary.json](summary.json) — recalculated pass rates, graded correctness, paired difference, 95% task bootstrap intervals (10,000 draws, seed 42), token totals, active time, and `budget_notice` counts.

## Accounting note

- `trials.json` sums completed `responses/*.json` saved per trial (`501` requests, `768,046` tokens).
- The run's private `admission.jsonl` (provider journal) settled `502` requests and `781,555` tokens with `0` open holds. The difference (`1` request, `13,509` tokens) is the `max_tokens`-stopped `react_budget` trial (`coding/stream_records`, repeat 2), which ended before saving its final response.
- All `59` graded trials matched their saved verdicts when regraded in fresh Docker containers via [regrade_outputs.py](../../scripts/regrade_outputs.py).
- Model revision was unverified (`revision: None` on all provider responses).

## Verify

```bash
make verify-results
```

Runs `uv run python -m scripts.publish_followups`, checking the pinned SHA-256 digest of `trials.json` and recomputing every field in `summary.json` offline.
