# Output-limit study · reviewed data

The [report](../../BENCHMARKS.md#output-limit-follow-up) compares two live runs on the same ten development tasks. Each run has 60 trials, matched by task and repeat across ReAct and Direct. The arms differ in context and tool access. Development workloads and repeated tasks limit generalization.

| Run | Experiment | Source evidence |
| --- | --- | --- |
| `b1-a7ee0bc3` | [Original 8,192-token B1](../../experiments/agents.yaml) | [Existing public bundle](../B1/b1-a7ee0bc3/). Original source digest could not be reconstructed from its recorded revision. |
| `b1-16k-8cc3aaa4` | [16,384-token follow-up](../../experiments/b1_16k.yaml) | [Measured source](https://github.com/Rishabhmk25/eval_harness/tree/891c86cc88f29316fd88baff3e6173b6edff31dc) matches the archived Python files and lockfile. |

The follow-up began with uncommitted changes on `015ebe0`. After the run, the 43 harness Python files and `uv.lock` were compared byte for byte with the private source snapshot. The corresponding commit is `891c86c`. Its canonical source digest is `26775850189dfc82aff8aaa12cc9d819eaf7310bca54a4f69558294cc61128be`. The [runner](../../harness/experiment.py) hashes a sorted JSON mapping from relative paths to SHA-256 file digests. This identifies the recorded harness source independently of the base commit. Exact replay additionally requires private exchanges and the correct images.

## Files

- [trials.json](trials.json) contains one row per scheduled trial, grouped by run ID.
- [summary.json](summary.json) contains the scores, task bootstrap intervals, token totals, and diagnostics computed from those rows.
- [outcomes.svg](outcomes.svg) shows the two runs grouped by outcome. Squares have no chronological meaning.

## Reading a row

| Field | Meaning |
| --- | --- |
| `arm`, `task`, `repeat` | Trial identity inside the run. Repeats are numbered 0 to 2. |
| `outcome`, `reason` | Primary outcome and recorded stop or grading reason. Only `passed` contributes a success. |
| `correct` | Stored grader verdict, checked against the grade artifact and test inventory. |
| `within_budget` | Whether the trial satisfied the budget rule. A wrong answer can still be within budget. |
| `changed` | At least one collected output differed byte for byte from its starter. |
| `requests` | Settled provider transmissions, reconciled to the attempt's admission journal. |
| `prompt_tokens`, `completion_tokens` | Provider usage across the trial. |
| `reasoning_tokens` | Subset of completion tokens reported as reasoning, summed when every call supplies it. Unknown values are null. |
| `active_ms` | Active solve duration rounded to milliseconds. |
| `empty`, `finish`, `output_limit` | Direct only. Whether assistant content was absent or blank, the provider finish reason, and the effective output allowance sent. Original B1 lacks per-call finish and allowance evidence. |

## Verification boundary

Run `make verify-results` from the repository root. The [study verifier](../../scripts/output_limit.py) checks the reviewed trial file digest, trial identities, original B1 outcomes, recalculated estimates, diagnostics, and chart. In each arm, three repeats contribute one task mean. The paired bootstrap resamples ten task differences with 10,000 draws and seed 42. The two run-level intervals describe within-run uncertainty.

Only the operator with the original private archives can regenerate the redacted candidate using `uv run python -m scripts.output_limit --prepare`. This command creates a new private review directory and refuses to overwrite it. Raw requests, replies, submitted files, environment values, and grader logs remain private. Public verification does not authenticate private provider reports or replay model calls.
