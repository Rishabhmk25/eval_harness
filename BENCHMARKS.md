# B1 benchmark report

[Overview](README.md) · [Experiment card](results/B1/b1-a7ee0bc3/agents.md) · [Trial records](results/B1/b1-a7ee0bc3/trials.json) · [Summary](results/B1/b1-a7ee0bc3/summary.json) · [Trace excerpt](results/B1/b1-a7ee0bc3/trace.json)

**Question** — With the same model and per-trial token and time ceilings, how often did iterative ReAct and single-call Direct repair the same Python projects?

**Result** — ReAct passed four more trials and used 245,739 more tokens. Of the 30 matched pairs, seven favored ReAct and three favored Direct. The other 20 pairs had the same pass or fail result. With only ten distinct tasks, the data support a description of this pilot and leave the ranking uncertain.

![Pass rates and paired difference with 95% task bootstrap intervals](docs/b1-results.svg)

## Results by task

Each cell counts passes in three repeats. The difference uses **Direct minus ReAct** in percentage points. The task links open the exact repair prompts.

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

## Efficiency and elapsed time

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

## Experiment design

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

The repository contains [20 coding tasks](tasks/coding), [two practice tasks](tasks/practice), and [15 tool scenarios](tasks/tools). Only the ten tasks in the [B1 plan](experiments/agents.yaml) contributed to these scores. Validation controls and scripted smoke tests contribute no benchmark observations.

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

The [verifier](scripts/verify_results.py) checks the complete schedule, allowed outcomes, coverage, provisional flag, paired estimate, interval, experiment card, and trace excerpt. The [chart generator](scripts/benchmark_chart.py) recomputes the arm intervals from the public trials. Run `uv run python -m scripts.benchmark_chart` to rebuild the SVG.

Open `analytics/demo.html` for the interactive comparison. The [distribution manifest](results/B1/b1-a7ee0bc3/DISTRIBUTION.json) lists the public fields. Token counts, latency, raw replies, and tool outputs require the private records. The demo labels its illustrative timelines as synthetic.

### Replay audit

The historical run used host adapters and in-process accounting. The recorded commit did not reproduce the archived source digest, and the original Docker image IDs were unavailable locally after rebuilding. The audit used rebuilt images in separate derived runs with no upstream calls.

| Replay result | ReAct | Direct |
| --- | ---: | ---: |
| Matched original pass | 21 | 18 |
| Matched original failure | 3 | 12 |
| Stopped on changed tool output | 6 | 0 |

**54 of 60 outcomes matched.** All three repeats of both `config_layers` and `stable_rank` diverged at event 14 on the digest of `ls -la`. The archive retained only the result hashes, so the differing fields are unknown. The six divergences received no new grade. The published benchmark remains unchanged.

For new runs, keep `source.zip`, the run directory, and the referenced images. Replay requires the recorded images by default. `--use-local-images` records both sets of IDs and keeps tool comparisons strict.

## Run a new comparison

Start with the [offline quickstart and Docker setup](README.md#run-an-experiment). Planning the experiment is free of provider calls.

```bash
uv run harness plan experiments/agents.yaml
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

The new live path routes inference through a Docker gateway. It estimates input tokens before sending, reserves the output allowance, and reconciles reported usage. Uncertain requests retain reservations. A model identity mismatch pauses admissions. A live resume can spend the remaining budget.

### Review an export

For a completed run matching the frozen B1 plan, choose a public-safe run ID and prepare a candidate inside the private run directory.

```bash
uv run python -m pytest -q tests/unit/test_review_b1.py
uv run harness export "$run_id"
review="runs/$run_id/review"
cat "$review"/{agents.md,trials.json,summary.json,trace.json}
```

Check all 60 trial keys, 30 planned pairs, coverage, and the experiment card against the private report. Inspect the trace excerpt for sensitive data. The public trial fields are arm, task, repeat, and outcome. The excerpt contains event numbers and kinds only.

After manual review, `uv run harness export "$run_id" --publish-reviewed` rebuilds the four files, compares them byte for byte with the candidate, and writes a new local directory under `results/B1/`. It also checks provider settings, image provenance, the admission journal, and source snapshots for new runs. Keep raw run data and credentials private.
