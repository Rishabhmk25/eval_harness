# Release Notes · v0.1.0 (B1 Descriptive Pilot)

## Overview

This release delivers the complete **Agent Eval Harness** (M0–M9): isolated Docker execution, bounded transfers and command deadlines, deterministic experiment planning, single-owner gateway budgeting, resumable runs, offline replay, paired bootstrap reporting, an offline demo bundle, and verified publication checks.

## Verified B1 Result (`results/B1/b1-a7ee0bc3/`)

- **Model**: Cerebras · `qwen-3.8-27b` (`temperature: 0`, `max_output_tokens: 8,192`)
- **Pack / Split**: `tasks/coding/` (10 original multi-file repairs, `development` split, 3 repeats each)
- **Coverage**: `60 / 60` valid trials, `30 / 30` matched pairs, `10 / 10` tasks, `0` unresolved holds, **`Provisional: False`**
- **Scores**:
  - `react` (iterative tools): **`73.3%`** (`22/30`, 95% CI `46.7%–100.0%`, `16,781.73` tok/success, `7.88s` median active)
  - `direct` (single-call baseline): **`60.0%`** (`18/30`, 95% CI `30.0%–90.0%`, `6,858.83` tok/success, `1.54s` median active)
  - **Paired difference (`direct − react`)**: **`−13.33 pp`** (`95% CI: −46.67 to +20.00 pp`)
- **Reproduction modes**:
  - Report regeneration: **supported offline without credentials** (`make verify-results`).
  - Full model-call replay: requires private `runs/b1-a7ee0bc3/` archive (excluded from Git).

## Unexpected Result Walkthrough

On **`coding/stable_rank`**, the single-call `direct` baseline scored **`3/3` (`passed`)** while iterative `react` scored **`0/3` (`limit_exceeded`)** — a **`+100.0 pp` reversal** in favor of `direct`.

Meanwhile, `react` achieved **`0/30` `wrong_answer` outcomes** overall (every failure was hitting the 10-call budget on `stable_rank`, `stream_records`, and two repeats of `config_layers`) and dominated `direct` by **`+100.0 pp`** each on `coding/atomic_export` (`3/3` vs `0/3`) and `coding/cache_scope` (`3/3` vs `0/3`).

## Limitations

- **Small task count (`n = 10`)**: The paired bootstrap interval (`−46.67` to `+20.00 pp`) spans zero and cannot support population-wide rankings.
- **Unverified model revision**: The provider omitted a stable model revision identifier for both arms.
- **Baseline comparability**: `direct` lacks iterative tool access; the external `mini-swe-agent` comparison remains pending.
- **Grading boundary**: Shared-process pytest grading assumes reviewed local workloads and does not protect against hostile submissions.
