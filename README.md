# Agent Eval Harness

Single-operator evaluation harness comparing coding agents under matched budgets with isolated Docker grading, resumable runs, and offline replay.

See [BUILD_GUIDE.md](BUILD_GUIDE.md) and [MODEL_ASSIGNMENTS.md](MODEL_ASSIGNMENTS.md) for the build plan and task ownership.

## Setup

Requires Python 3.12, `uv`, and Docker (for integration tests and sandboxed runs).

```bash
make setup
uv run harness --help
make test
make lint
```

## Quick review path (no credentials required)

```bash
make setup
make demo
make verify-results
```

- **Verified B1 results**: see [RELEASE_NOTES.md](RELEASE_NOTES.md), [summary.json](results/B1/b1-a7ee0bc3/summary.json), and [DISTRIBUTION.json](results/B1/b1-a7ee0bc3/DISTRIBUTION.json).
- **License**: [MIT](LICENSE).

## Docker images

```bash
make images
```

No provider credentials are required for setup, linting, unit tests, or offline Docker checks.

## Review the B1 comparison offline

The [reviewed direct baseline](results/B1/b1-a7ee0bc3/summary.json) covers all 30 pairs across ten development tasks. ReAct passed 22 of 30 trials and direct generation passed 18 of 30. The paired difference (direct minus ReAct) was −13.33 percentage points. The 95% task bootstrap interval spans −46.67 to +20.00 points and includes zero. The provider returned no model revision identifier, so the exact revision is unverified. See the [trial records](results/B1/b1-a7ee0bc3/trials.json), [trace excerpt](results/B1/b1-a7ee0bc3/trace.json) and [experiment card](results/B1/b1-a7ee0bc3/agents.md).

For a fresh review, use a completed private run matching [the frozen plan](experiments/agents.yaml). Use its public-safe run ID below. From the repository root, prepare the candidate and inspect all four files.

```bash
run_id=REPLACE_WITH_RUN_ID
uv run python -m pytest -q tests/unit/test_review_b1.py
uv run harness export "$run_id"
review="runs/$run_id/review"
cat "$review"/{agents.md,trials.json,summary.json,trace.json}
```

Check the task names and experiment card against the reviewed originals. Confirm 60 unique arm, task and repeat combinations, 30 planned pairs and the measured coverage against the private report. Inspect the excerpt for private tests and credentials. The regression test seeds private test source and a dummy secret in nested evidence, requests and events. The script writes a private candidate and refuses pending trials. After manual approval, the command below rebuilds the four files, compares them byte for byte with the candidate and writes a fresh directory under `results/B1/<run_id>/`. It requires provider and image metadata and the admission journal. Review the run ID too, since it becomes the public directory name.

```bash
uv run harness export "$run_id" --publish-reviewed
```

The trial allowlist contains arm, task, repeat and outcome. The excerpt shows up to 12 event numbers and recognized event kinds from the first conclusive ReAct attempt in schedule order. Unknown kinds appear as `other`. The bundle supports paired score calculation. Model replay requires private artifacts.

This descriptive development pilot compares iterative ReAct with a single-call direct baseline that lacks iterative tools. The external-agent comparison is pending. The bootstrap resamples ten tasks. Repeats measure within-task variation. Shared-process grading assumes reviewed submissions. The synthetic review test supplies no measured pilot scores.
