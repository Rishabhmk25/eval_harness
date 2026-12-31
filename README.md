# Agent Eval Harness

Run coding agents on the same tasks, grade their patches in fresh Docker containers, and compare **correctness, token use, and time** across matched trials. The harness keeps the attempt history, so you can resume an interrupted run or replay a recorded model exchange offline.

[Benchmark report](BENCHMARKS.md) · [Quickstart](#quickstart) · [Run an experiment](#run-an-experiment) · [How it works](#how-it-works) · [Testing](#testing)

## When a correct patch counts as a failure

The first run recorded eight ReAct failures. **All eight patches passed the grader.** ReAct had asked for another tool action on its last allowed turn. Direct failed 12 trials for a different reason. It returned no answer at the 8,192-token ceiling and left the files unchanged.

We regraded all 60 saved submissions in fresh Docker containers, then ran both configurations again with a 16,384-token output ceiling. Both experiments used Cerebras `qwen-3.8-27b`, ten Python repairs, three repeats per task, and a 30,000-token budget per trial.

![In 30 trials per configuration, ReAct had 22 passes and 8 correct patches stopped at the call limit in each run. Direct went from 18 to 24 passes as empty replies fell from 12 to 6.](results/output_limit/outcomes.svg)

**Direct went from 18 to 24 passes when the output limit doubled.** All six new successes came from two tasks (`atomic_export` and `cache_scope`) that each needed more than 14,000 completion tokens. On the six remaining empty replies (`config_layers` and `stream_records`), the provider counted all 16,384 tokens as reasoning. The original run lacked that breakdown, so we cannot assign the same cause to its failures.

ReAct finished within budget on 22 trials in each run, although all 30 sets of files passed grading. The paired 95% intervals for Direct minus ReAct were **−46.67 to +20.00** and **−10.00 to +30.00** percentage points. Both include zero. Because default ReAct is not told its call limit, the harness now supports an opt-in `call_budget_notice` flag that reports total and remaining model calls (with a warning before the final call). The [call-budget ablation](experiments/call_budget.md) is planned to test it against default ReAct and has not been run on Cerebras yet.

The primary score requires correct files **and** a finish within budget. Direct gets the editable file and one generation. ReAct can inspect the project and public tests, run commands, and revise its work. Those differences and the small task set limit what the scores tell us about either approach.

### Published benchmark summary

| Metric | Original B1 (8,192 cap) | Follow-up (16,384 cap) |
| --- | ---: | ---: |
| Matched pairs (10 coding tasks × 3 repeats) | 30/30 | 30/30 |
| ReAct within-budget passes (`graded correct`) | 22/30 — 73.3% (`30/30`) | 22/30 — 73.3% (`30/30`) |
| Direct within-budget passes (`empty replies`) | 18/30 — 60.0% (`12`) | 24/30 — 80.0% (`6`) |
| Direct minus ReAct (95% paired bootstrap CI) | −13.33 pp (−46.67 to +20.00) | +6.67 pp (−10.00 to +30.00) |
| Total tokens (`ReAct` / `Direct`) | 492,657 (`369,198` / `123,459`) | 585,282 (`371,229` / `214,053`) |
| Median active time (`ReAct` / `Direct`) | 7.88 s / 1.54 s | 7.57 s / 1.71 s |
| Unresolved charge holds | 0 | 0 |

[Compare the two runs](BENCHMARKS.md#output-limit-follow-up) · [Inspect 120 trial records](results/output_limit/trials.json) · [Call-budget ablation](experiments/call_budget.md) · [Read the scoring rules](docs/design.md)

### Call-budget pilot and roadmap

Before running the full Cerebras ablation, we ran a single-task Inferway smoke check using [call_budget_pilot.yaml](experiments/call_budget_pilot.yaml) (`qwen/qwen4-35b-a3b-uncensored`, `practice/is_palindrome`, `max_model_calls: 6`, `output_limit: 4096`). Both arms passed with `8/8` requests settled (`8,554` tokens, `0` open holds; model revision unverified):

| Arm | Outcome | Model calls | Active time | Tokens (`prompt` / `completion`) | `budget_notice` events |
| --- | --- | ---: | ---: | ---: | --- |
| `react` | `passed` | 5 | 14.18 s | 5,895 (`4,799` / `1,096`) | 0 |
| `react_budget` | `passed` | 3 | 7.61 s | 2,659 (`2,103` / `556`) | 2 (`5 of 6`, `4 of 6` remaining) |

This is a **plumbing smoke check, not a benchmark result**: raw records remain private (not covered by `make verify-results`), `n = 1` cannot distinguish the arms, and stopping on call 3 of 6 did **not** trigger the 1-call-remaining final warning live.

| Next experiment | Plan | Status |
| --- | --- | --- |
| Final-call warning smoke check | Tighten `max_model_calls` or pick a call-10 task on Inferway | Pending |
| Call-budget visibility ablation (`react` vs `react_budget`, 60 trials) | [call_budget.yaml](experiments/call_budget.yaml) · [protocol](experiments/call_budget.md) | Planned (not yet run on Cerebras) |
| Multi-file coding repairs (5 two-module tasks) | [multifile.yaml](experiments/multifile.yaml) · [tasks](tasks/multifile) | Controls verified offline; not yet live-scored |

## Quickstart

Use Python 3.12, [uv](https://docs.astral.sh/uv/), and Make. The first install needs network access or a populated package cache. You can inspect the benchmark without Docker or API credentials.

```bash
git clone https://github.com/Rishabhmk25/eval_harness.git
cd eval_harness
make setup
make verify-results
make demo
```

`make verify-results` checks the original experiment card, trial identities, outcomes, coverage, intervals, trace excerpt, and chart. It also recalculates both runs' grading and output diagnostics. Each run has 30 matched pairs across 10 tasks.

Open **`analytics/demo.html`** in a browser to explore the original 8,192-token pilot. Choose **Differing scores** and select `stable_rank` to inspect the three repeats. Switch the cost chart between tokens and active seconds. The task matrix uses measured B1 results. The side-by-side trace viewer uses labeled synthetic examples.

## Run an experiment

### Start with four offline trials

Use a Linux host with a running Docker daemon. The first build may need to download image layers. The [smoke experiment](experiments/smoke.yaml) uses scripted model replies on two practice tasks, twice each.

```bash
make images
uv run harness doctor
uv run harness run experiments/smoke.yaml --run-id smoke-local --concurrency 1
uv run harness report smoke-local
```

A successful run prints `completed=4 pending=0`. Open `runs/smoke-local/report.md` for the results or read `summary.json` for machine-readable metrics. Give each new run a unique ID.

### Resume or replay

```bash
uv run harness resume smoke-local
uv run harness replay smoke-local --offline --arm react --task practice/is_palindrome --repeat 0
```

Resume checks the original schedule, task digests, source, images, and configuration. A completed run starts zero new trials. Replay reads recorded replies, re-executes tools, and writes a separate run. It stops if a request, tool result, or grade changes.

If a recorded image is unavailable, `--use-local-images` explicitly opts into a comparison with rebuilt images. The derived manifest records both sets of image IDs. See [replay limits](BENCHMARKS.md#replay-audit) before interpreting historical results.

### Compare two configurations

The [reminder experiment](experiments/reminder.yaml) tests whether the runner logs and accounts for a reminder after three repeated tool requests without progress. Its replies are scripted, so it measures the harness behavior only.

```bash
uv run harness run experiments/reminder.yaml --run-id reminder-local
uv run harness diff reminder-local/react reminder-local/reminder --json
uv run harness report reminder-local
```

The difference always means **second configuration minus first**. The report includes coverage, per-attempt diagnostics, trace completeness, and usage.

### Use a live provider

Planning is offline. Review the resolved tasks and spend ceilings before providing credentials.

```bash
uv run harness plan experiments/pilot.yaml
uv run harness plan experiments/agents.yaml
uv run harness plan experiments/call_budget.yaml
```

> [!WARNING]
> A live probe, run, or resume can incur charges. Set `CEREBRAS_BASE_URL` and `CEREBRAS_API_KEY` in your shell for the example below. The CLI reads environment variables directly. Keep credentials out of experiment files.

```bash
uv run harness doctor --live --experiment experiments/pilot.yaml --max-requests 2
uv run harness run experiments/pilot.yaml
```

The probe allows two transmissions and a 4,000-token budget. The [practice pilot](experiments/pilot.yaml) allows 20 transmissions and 60,000 tokens. The [full B1 plan](experiments/agents.yaml) and the [call-budget ablation](experiments/call_budget.yaml) have much higher limits. For a small Inferway check of `call_budget_notice`, use [call_budget_pilot.yaml](experiments/call_budget_pilot.yaml) with `INFERWAY_BASE_URL` and `INFERWAY_API_KEY`. See [running a new benchmark](BENCHMARKS.md#run-a-new-comparison) and [provider settings](config/providers.yaml) before scaling up.

## How it works

```mermaid
flowchart LR
    Plan[Experiment YAML and task files] --> Runner[Host runner]
    Runner --> Adapter[ReAct or Direct]
    Adapter --> Model[Scripted replies or live gateway]
    Adapter --> Workspace[Docker workspace]
    Workspace -->|Declared outputs| Grader[Fresh Docker grader]
    Runner --> Records[Private run directory]
    Model --> Records
    Grader --> Records
    Records --> Report[Report and paired comparison]
```

- **Plan** — Freeze the task schedule, model settings, limits, and task digests. New runs also save the harness Python source and dependency lockfile in `source.zip`.
- **Execute** — Built-in adapters run on the host. Live inference goes through a Docker gateway that reserves usage before each transmission, counts retries, and pauses on model identity mismatch. Workspaces receive no provider keys.
- **Grade** — Only declared output files move to a fresh grader. The Python grader shares a process with submitted code. Use reviewed workloads on a dedicated worker.
- **Analyze** — Compare matching task and repeat IDs. Reports separate selected-trial efficiency from total provider charges across attempts. Keep `runs/`, `cache/`, and environment files private.

The current runner supports ReAct and Direct. The external CLI adapter is experimental. The [historical B1 run](RELEASE_NOTES.md) used in-process accounting. The follow-up used the Docker gateway. See [design notes](docs/design.md) for retry reservations, replay divergence, and grading limitations.

## Task packs

| Pack | Tasks | Purpose |
| --- | ---: | --- |
| [Practice](tasks/practice) | 2 | Exercise the complete runner before a benchmark |
| [Coding](tasks/coding) | 20 | Single-file repairs, including the ten development tasks shared by both runs |
| [Multi-file](tasks/multifile) | 5 | Coordinate two modules for dependency scheduling, availability, streaming CSV, inventory replication, or credit allocation |
| [Tools](tasks/tools) | 15 | Validate tool sequences and resulting state |

The multi-file controls check that applying either reference file alone still fails. These tasks have a [separate experiment plan](experiments/multifile.yaml) and have not been scored with a live model.

## Testing

| Command | Coverage |
| --- | --- |
| `make lint` | Ruff and strict mypy |
| `make test` | Tests that do not require Docker |
| `uv run python -m pytest -q tests` | Full suite including Docker integration tests after `make images` |
| `uv run harness validate-pack tasks/coding` | Reference, starter, and available incomplete repairs in fresh graders |
| `uv run harness validate-pack tasks/tools` | Accepted and rejected tool sequences |
| `uv run harness validate-pack tasks/multifile` | Two rounds of controls for five two-module repairs |
| `make verify-results` | Public scores, bootstrap intervals, and output diagnostics |

## Extend the harness

| To add | Start here |
| --- | --- |
| A task | Copy a [practice task](tasks/practice/is_palindrome), update its prompt, starter, reference, and tests, then validate the pack and add a fixture. |
| An adapter | Implement [`Adapter.solve`](harness/types.py), wire it into the [runner](harness/experiment.py), and declare its [capabilities](harness/compatibility.py). |
| A scorer | Implement the [scorer contract](harness/types.py), register the [task format](harness/tasks.py), and test positive and negative controls. |

[Planning archive](docs/planning/) · [Release notes](RELEASE_NOTES.md) · [MIT license](LICENSE)
