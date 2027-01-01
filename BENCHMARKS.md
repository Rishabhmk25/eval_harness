# Coding benchmark report

[Overview](README.md) · [Follow-up plan](experiments/b1_16k.md) · [Experiment card](results/B1/b1-a7ee0bc3/agents.md) · [Trial records](results/B1/b1-a7ee0bc3/trials.json) · [Summary](results/B1/b1-a7ee0bc3/summary.json) · [Trace excerpt](results/B1/b1-a7ee0bc3/trace.json)

**Question** — With the same model and per-trial token and time ceilings, how often did iterative ReAct and single-call Direct repair the same Python projects?

**What counted as a pass?** A correct patch also had to finish within budget. In the original run, all eight ReAct limit outcomes contained correct patches. Direct's 12 failures submitted no edit. These two failure modes explain the entire difference in the primary score.

## Output limit follow-up

**Direct went from 18 to 24 passes when the output limit doubled.** All six new successes came from two tasks (`atomic_export` and `cache_scope`) that each needed more than 14,000 completion tokens. ReAct stayed at 22 within-budget passes, with all 30 patches passing grading and eight still stopping at the ten-call limit. Both paired 95% intervals include zero.

![Budget-compliant passes, correct patches at the call limit, and empty replies for the two runs](results/output_limit/outcomes.svg)

| Metric | Original B1 | Follow-up |
| --- | ---: | ---: |
| Output ceiling per call | 8,192 | 16,384 |
| Matched pairs | 30/30 | 30/30 |
| ReAct graded correct | 30/30 | 30/30 |
| ReAct within-budget passes | 22/30 (73.3%) | 22/30 (73.3%) |
| Direct graded correct and within budget | 18/30 (60.0%) | 24/30 (80.0%) |
| Direct empty replies | 12/30 | 6/30 |
| Both passed / ReAct only / Direct only / neither | 15 / 7 / 3 / 5 | 21 / 1 / 3 / 5 |
| Direct minus ReAct | −13.33 pp | +6.67 pp |
| 95% paired task bootstrap interval | −46.67 to +20.00 pp | −10.00 to +30.00 pp |
| ReAct requests / tokens | 257 / 369,198 | 257 / 371,229 |
| Direct requests / tokens | 30 / 123,459 | 30 / 214,053 |
| Total tokens | 492,657 | 585,282 |
| Unresolved holds | 0 | 0 |

### Where did the extra tokens go?

Only two tasks changed Direct's pass count. They account for all six additional successes. These values are **per Direct call** in the follow-up and were identical across the three repeats of each listed task. Reasoning tokens are included in completion tokens.

| Task | Original → follow-up passes | Completion tokens | Reasoning tokens | Finish reason |
| --- | ---: | ---: | ---: | --- |
| `atomic_export` | 0 → 3 | 15,357 | 15,219 | `stop` |
| `cache_scope` | 0 → 3 | 14,841 | 14,749 | `stop` |
| `config_layers` | 0 → 0 | 16,384 | 16,384 | `length` |
| `stream_records` | 0 → 0 | 16,384 | 16,384 | `length` |

In all six empty follow-up responses, the provider attributed the full allowance to reasoning. The original 12 empty replies also reached their ceiling, but B1 captured neither a finish reason nor a reasoning-token count. Their cause remains unconfirmed. For the remaining six tasks, Direct passed all 18 trials in both runs.

The follow-up's 95% task intervals are 46.7–100.0% for ReAct and 50.0–100.0% for Direct. Their median active times were 7.57 s and 1.71 s respectively. The two runs reuse the same ten development tasks. Neither paired interval excludes zero. A change in rank here does not establish a general winner or a causal effect size for the cap.

### What stayed fixed and what changed?

The [follow-up plan](experiments/b1_16k.yaml) differs from the [original plan](experiments/agents.yaml) only in name and output ceiling. Both use one worker, temperature zero, and the same schedule. The gateway lowers a per-call allowance when necessary to stay within the 30,000-token trial budget. All 30 follow-up Direct calls received the full 16,384-token allowance.

The original run used in-process accounting. The follow-up used a Docker gateway, new telemetry, and rebuilt images. All responses named the requested model, but the provider supplied no stable revision. Other local validation ran concurrently during parts of the follow-up, so the timings should be read as observations on this host.

[Trial diagnostics](results/output_limit/trials.json) · [Computed summary](results/output_limit/summary.json) · [Measurement notes](experiments/b1_16k.md) · [Source and data provenance](results/output_limit/README.md)

## Call-budget visibility ablation

**Telling ReAct its call budget eliminated all nine `max_model_calls` stops (`cb-16k-02`).** Default ReAct (`react`) and budget-aware ReAct (`react_budget`, with `call_budget_notice: true`) ran interleaved on the same ten development tasks, `3` repeats each, at `16,384` output tokens / `30,000` trial tokens / `10` calls max (Cerebras `qwen-3.8-27b`, temperature `0`).

| Metric | `react` (control) | `react_budget` (treatment) |
| --- | ---: | ---: |
| Within-budget passes | 21/30 (70.0%) | **29/30 (96.7%)** |
| 95% task bootstrap interval | 40.0% to 100.0% | 90.0% to 100.0% |
| Graded correct (`ungraded`) | 30/30 (`0`) | 29/30 (`1`) |
| `max_model_calls` stops | 9 *(all 9 correct)* | **0** |
| `max_tokens` stops | 0 | 1 (`coding/stream_records` r2) |
| `budget_notice` events (`final-call warnings`) | 0 (`0`) | 214 (`4` — all 4 passed) |
| Saved response requests / tokens | 258 / 373,118 | 243 / 394,928 |
| Median active time | 7.57 s | 8.11 s |

- **Paired difference (`react_budget − react`)**: **`+26.67 pp`** (95% task bootstrap interval **`0.00 to +53.33 pp`**). Because the lower bound sits at `0.00`, this run is strong evidence on these ten tasks without claiming universal significance.
- **Token trade-off**: the added notice messages increased prompt tokens (`337,204` vs `310,985` across saved responses) and pushed one `stream_records` repeat over the `30,000`-token ceiling before collection (`admission.jsonl` total: `502` requests, `781,555` tokens, `0` holds).
- **Regrade**: all `59` graded trials matched their saved verdicts in fresh Docker containers via [regrade_outputs.py](scripts/regrade_outputs.py). Model revision was unverified (`revision: None`).

[Sanitized trials](results/call_budget/trials.json) · [Summary](results/call_budget/summary.json) · [Provenance](results/call_budget/README.md) · [Protocol](experiments/call_budget.md)

## Multi-file repairs

**Both arms scored `0/15` on the five two-module tasks at the `16,384` / `30,000`-token ceilings (`mf-16k-01`).** This run used Cerebras `qwen-3.8-27b`, temperature `0`, `3` repeats per task across `multifile/build_waves`, `capacity_calendar`, `chunked_import`, `inventory_sync`, and `invoice_credits`.

| Metric | `react` | `direct` |
| --- | ---: | ---: |
| Within-budget passes | 0/15 (0.0%) | 0/15 (0.0%) |
| `max_tokens` stops (`ungraded`) | 11 | 0 |
| `tests_failed` / `missing_output` | 4 (`tests_failed`) | 15 (`missing_output`) |
| Full-reasoning `length` truncations | 4 | **15** |
| Saved response requests / tokens | 76 / 337,478 | 15 / 252,171 |
| Median active time | 14.90 s | 9.24 s |

- **Why both failed**: every single Direct call consumed all `16,384` completion tokens on reasoning (`15 × 16,384 = 245,760` completion tokens) and emitted no files. Eleven ReAct trials exhausted the `30,000`-token trial ceiling; the remaining four ended `tests_failed` after hitting `finish_reason: length` with all completion tokens attributed to reasoning (`admission.jsonl` total: `96` requests, `655,025` tokens, `0` holds).
- **Regrade**: all `19` graded trials (`15` Direct + `4` ReAct) matched their saved verdicts in fresh Docker containers via [regrade_outputs.py](scripts/regrade_outputs.py). Model revision was unverified (`revision: None`).

[Sanitized trials](results/multifile/trials.json) · [Summary](results/multifile/summary.json) · [Provenance](results/multifile/README.md) · [Plan](experiments/multifile.yaml)

## Original B1 · 8,192 output tokens

ReAct passed four more trials under this rule and used 245,739 more tokens. Of the 30 matched pairs, seven favored ReAct and three favored Direct. The other 20 pairs had the same pass or fail result. With only ten distinct tasks, the data support a description of this pilot and leave the ranking uncertain.

![Pass rates and paired difference with 95% task bootstrap intervals](docs/b1-results.svg)

### Original results by task

Each cell counts within-budget passes in three repeats. The difference uses **Direct minus ReAct** in percentage points. The task links open the exact repair prompts.

| Task | Repair requirement | ReAct | Direct | Difference |
| --- | --- | ---: | ---: | ---: |
| [atomic_export](tasks/coding/atomic_export/task.yaml) | Preserve the target and clean up temporary files after a failed write | 3/3 | 0/3 | −100.00 |
| [cache_scope](tasks/coding/cache_scope/task.yaml) | Prevent cache collisions across tenants, locales, and item IDs | 3/3 | 0/3 | −100.00 |
| [config_layers](tasks/coding/config_layers/task.yaml) | Preserve explicit false and zero overrides | 1/3 | 0/3 | −33.33 |
| [cursor_pages](tasks/coding/cursor_pages/task.yaml) | Continue pagination through empty pages | 3/3 | 3/3 | 0.00 |
| [decimal_totals](tasks/coding/decimal_totals/task.yaml) | Round each line item before summing | 3/3 | 3/3 | 0.00 |
| [join_orders](tasks/coding/join_orders/task.yaml) | Retain unmatched orders and reject duplicate customers | 3/3 | 3/3 | 0.00 |
| [retry_policy](tasks/coding/retry_policy/task.yaml) | Respect the attempt limit and propagate final failures | 3/3 | 3/3 | 0.00 |
| [stable_rank](tasks/coding/stable_rank/task.yaml) | Break ties before paginating ranked items | 0/3 | 3/3 | +100.00 |
| [stream_records](tasks/coding/stream_records/task.yaml) | Decode UTF-8 lines across arbitrary byte boundaries | 0/3 | 0/3 | 0.00 |
| [time_windows](tasks/coding/time_windows/task.yaml) | Normalize timestamps to UTC before hourly bucketing | 3/3 | 3/3 | 0.00 |
| **Overall** | **10 development tasks** | **22/30** | **18/30** | **−13.33** |

### What the aggregate hides

| Matched outcome | Direct passed | Direct failed |
| --- | ---: | ---: |
| **ReAct passed** | 15 | 7 |
| **ReAct failed** | 3 | 5 |

- **Every ReAct failure reached the ten-call ceiling.** This happened three times each on `stable_rank` and `stream_records`, and twice on `config_layers`. Direct solved `stable_rank` on every repeat.
- **Every Direct failure left the starter file unchanged.** Each of those 12 responses had null assistant content and 8,192 completion tokens. The grader recorded `wrong_answer`. The original archive lacks finish reasons, so the exact cause is unknown. New runs preserve the provider finish reason when available and flag missing output.
- **Both configurations failed every `stream_records` trial.** The identical score masks two different failure modes. ReAct exhausted its call allowance and Direct produced no edit.

### Regrading the original submissions

The saved `record.json` and `grade.json` agree on all eight limit outcomes. We also checked all 60 original output directories in fresh Docker graders against the original task digests and test inventories using [regrade_outputs.py](scripts/regrade_outputs.py). All 60 grader verdicts matched. This checks the final files independently of the agent trajectory.

| ReAct task | Repeats stopped at call ten | Correct among those stopped | Within-budget passes on the task |
| --- | --- | ---: | ---: |
| `config_layers` | 0, 2 | 2/2 | 1/3 |
| `stable_rank` | 0, 1, 2 | 3/3 | 0/3 |
| `stream_records` | 0, 1, 2 | 3/3 | 0/3 |
| **All affected tasks** | **8 repeats** | **8/8** | **1/9** |

ReAct can write a valid patch and still ask for tools on its last turn. The [scoring rule](harness/runner.py) gives the call limit precedence over the diagnostic grade. In particular, `stable_rank` had six correct submissions across both arms. Only Direct finished within budget.

| Original subset | Pairs | Direct passes | ReAct passes | ReAct correct patches |
| --- | ---: | ---: | ---: | ---: |
| Direct returned content | 18 | 18 | 15 | 18 |
| Direct returned no content | 12 | 0 | 7 | 12 |
| **All pairs** | **30** | **18** | **22** | **30** |

Filtering on Direct's response removes every Direct failure. That selection explains the apparent reversal in the 18-pair subset and makes it unsuitable for ranking. The original score keeps all 30 pairs.

## Original efficiency and elapsed time

The private report for run `b1-a7ee0bc3` supplied the figures below. All 60 trials had token usage. The admission journal reconciled to **287 settled requests, 492,657 tokens, and zero open reservations**. No currency estimate is implied.

| Metric | ReAct | Direct |
| --- | ---: | ---: |
| Requests | 257 | 30 |
| Prompt tokens | 308,100 | 4,605 |
| Completion tokens | 61,098 | 118,854 |
| Total tokens | 369,198 | 123,459 |
| Mean tokens per trial | 12,306.6 | 4,115.3 |
| Tokens per success | 16,781.73 | 6,858.83 |
| Mean active time | 7.70 s | 2.58 s |
| Median active time | 7.88 s | 1.54 s |
| 95th percentile active time | 12.00 s | 4.87 s |
| Median wall time | 11.01 s | 4.60 s |

ReAct spent most of its tokens on input. Direct spent most on completion. Tokens per success divides **all selected-trial tokens**, including failed trials, by the number of passes. Active time measures the solve phase. Wall time also includes work such as workspace setup and grading.

## Original experiment design

| Setting | Historical B1 run |
| --- | --- |
| Provider and model | Cerebras `qwen-3.8-27b`, temperature 0, provider revision unavailable |
| Tasks | 10 Python repairs from the development split, 3 repeats each, 2 configurations |
| ReAct | Read and write files, inspect the client and public tests, run commands, up to 10 model calls |
| Direct | One call with the task and editable file, JSON file replacement, no iterative tools |
| Token limits | 30,000 per trial, up to 8,192 output tokens per call |
| Time limits | 300 s active, 900 s hard limit, 30 s grading |
| Scheduling | One worker, schedule seed 42, one attempt per trial, up to four transport transmissions per call |
| Run ceilings | 750 transmissions and 1,800,000 tokens |
| Coverage | 60/60 valid trials, 30/30 matched pairs, 10/10 matched tasks, no unresolved trials |

The repository contains [20 original coding tasks](tasks/coding), [five multi-file tasks](tasks/multifile), [two practice tasks](tasks/practice), and [15 tool scenarios](tasks/tools). Only the ten tasks in the [B1 plan](experiments/agents.yaml) contributed to these scores. Validation controls and scripted smoke tests contribute no benchmark observations.

### Scoring and uncertainty

1. Grade declared outputs against the task's test inventory in a fresh container. A passed trial scores 1. A conclusive failure scores 0. Report unresolved infrastructure failures separately.
2. Average repeats within each task, then average the task means with equal weight. In this balanced run those estimates equal the raw pass fractions.
3. Match by task and repeat. For each pair subtract ReAct's score from Direct's. Average these differences within each task, then average across tasks. The seven ReAct-only and three Direct-only successes yield `(3 − 7) / 30 × 100 = −13.33` percentage points.
4. Resample the ten task means with replacement 10,000 times using seed 42. Use the 2.5th and 97.5th percentiles with linear interpolation. For the paired interval, resample the ten within-task differences together with their signs.

| Estimate | Value | 95% task bootstrap interval |
| --- | ---: | ---: |
| ReAct pass rate | 73.3% | 46.7% to 100.0% |
| Direct pass rate | 60.0% | 30.0% to 90.0% |
| Direct minus ReAct | −13.33 pp | −46.67 to +20.00 pp |

The [comparison code](harness/analysis/diff.py) flags results as provisional when either pair or task coverage falls below 90%. Full coverage here leaves substantial sampling uncertainty. Three repeats of one task still represent one distinct repair problem.

### Limits on interpretation

The configurations differed in prompt context, available tools, and number of calls. These results cannot isolate the effect of iteration. The tasks are public development examples, and previous exposure is possible. The provider supplied no stable revision identifier. Python submissions run alongside pytest, so grading assumes reviewed local workloads. The external agent integration has no score in this comparison.

## Reproduce the public scores

From the repository root, with Python 3.12, Make, and uv installed, run the following commands. No model credentials or Docker daemon are needed.

```bash
make setup
make verify-results
make demo
```

The [output-limit verifier](scripts/output_limit.py) checks the reviewed trial digest and recomputes per-run diagnostics from the public numeric fields. The [B1 verifier](scripts/verify_results.py) checks the complete schedule, allowed outcomes, coverage, provisional flag, paired estimate, interval, experiment card, and trace excerpt. The [chart generator](scripts/benchmark_chart.py) recomputes the arm intervals from the public trials. Run `uv run python -m scripts.benchmark_chart` to rebuild the SVG.

Open `analytics/demo.html` for the interactive comparison. The [distribution manifest](results/B1/b1-a7ee0bc3/DISTRIBUTION.json) lists the public fields. The separate [output-limit data](results/output_limit/) include numeric usage, active time, and grading diagnostics. Raw replies and submitted files remain private. The demo labels its illustrative timelines as synthetic.

### Replay audit

The historical run used host adapters and in-process accounting. The recorded commit did not reproduce the archived source digest, and the original Docker image IDs were unavailable locally after rebuilding. The audit used rebuilt images in separate derived runs with no upstream calls.

| Replay result | ReAct | Direct |
| --- | ---: | ---: |
| Matched original pass | 21 | 18 |
| Matched original failure | 3 | 12 |
| Stopped on changed tool output | 6 | 0 |

**54 of 60 outcomes matched.** All three repeats of both `config_layers` and `stable_rank` diverged at event 14 on the digest of `ls -la`. The archive retained only the result hashes, so the differing fields are unknown. These six trajectories have no replay verdict. Regrading the saved outputs separately confirmed the original file grades. The published benchmark remains unchanged.

For new runs, keep `source.zip`, the run directory, and the referenced images. Replay requires the recorded images by default. `--use-local-images` records both sets of IDs and keeps tool comparisons strict.

## Run a new comparison

Start with the [offline quickstart and Docker setup](README.md#run-an-experiment). Planning the experiment is free of provider calls.

```bash
uv run harness plan experiments/agents.yaml
uv run harness plan experiments/b1_16k.yaml
```

> [!WARNING]
> The following commands can spend provider credits. Check your account limits and the [provider configuration](config/providers.yaml). Set `CEREBRAS_BASE_URL` and `CEREBRAS_API_KEY` in the shell. Choose a unique run ID and review the ceilings above before starting.

```bash
uv run harness doctor --live --experiment experiments/pilot.yaml --max-requests 2
uv run harness run experiments/pilot.yaml
```

Inspect the practice result first. To run the full 60-trial comparison, use the following commands.

```bash
run_id=b1-local-01
uv run harness run experiments/agents.yaml --run-id "$run_id"
uv run harness report "$run_id"
uv run harness diff "$run_id/react" "$run_id/direct" --json
```

For the higher output ceiling, set a fresh run ID and use `experiments/b1_16k.yaml` in place of `experiments/agents.yaml`. The new live path routes inference through a Docker gateway. It estimates input tokens before sending, reserves the output allowance, and reconciles reported usage. Uncertain requests retain reservations. A model identity mismatch pauses admissions. A live resume can spend the remaining budget.

### Review an export

The four-file export below applies only to the original 8,192-token plan. For a completed run matching that plan, choose a public-safe run ID and prepare a candidate inside the private run directory.

```bash
uv run python -m pytest -q tests/unit/test_review_b1.py
uv run harness export "$run_id"
review="runs/$run_id/review"
cat "$review"/{agents.md,trials.json,summary.json,trace.json}
```

Check all 60 trial keys, 30 planned pairs, coverage, and the experiment card against the private report. Inspect the trace excerpt for sensitive data. The public trial fields are arm, task, repeat, and outcome. The excerpt contains event numbers and kinds only.

After manual review, `uv run harness export "$run_id" --publish-reviewed` rebuilds the four files, compares them byte for byte with the candidate, and writes a new local directory under `results/B1/`. It also checks provider settings, image provenance, the admission journal, and source snapshots for new runs. Keep raw run data and credentials private.
