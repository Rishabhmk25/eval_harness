# B1 descriptive pilot

The [reviewed bundle](results/B1/b1-a7ee0bc3/) covers 60 valid trials on ten development tasks, three repeats per task and 30 matched pairs. Both arms requested Cerebras `qwen-3.8-27b` at temperature 0 with 8,192 output tokens per call. The provider did not return a stable revision identifier.

| Metric | ReAct | Direct |
| --- | ---: | ---: |
| Passes | 22/30 | 18/30 |
| Equal-task pass rate | 73.3% | 60.0% |
| 95% task bootstrap interval | 46.7–100.0% | 30.0–90.0% |
| Upstream requests | 257 | 30 |
| Total tokens | 369,198 | 123,459 |
| Mean tokens per trial | 12,306.6 | 4,115.3 |
| Mean active seconds per trial | 7.703 | 2.583 |
| Tokens per success | 16,781.73 | 6,858.83 |
| Median active time | 7.88 s | 1.54 s |

Neither arm dominated the other. ReAct had a higher observed pass rate and used more time and tokens per trial. The paired difference for Direct minus ReAct was **−13.33 percentage points** with a 95% task bootstrap interval of **−46.67 to +20.00**. The interval includes zero. The journal reconciled to 287 settled requests, 492,657 tokens and zero outstanding holds.

## Why the configurations disagreed

On `coding/stable_rank`, Direct passed all three repeats and ReAct reached its ten-call limit every time. On `coding/atomic_export` and `coding/cache_scope`, ReAct passed all six trials and Direct passed none.

All eight ReAct failures were limit outcomes. All 12 Direct failures had null content, 8,192 completion tokens and unchanged starter files. The grader recorded wrong answers. The historical responses lack finish reasons, so reaching the output ceiling alone cannot establish why the content was empty.

Direct saw the editable file and had one generation. ReAct could also inspect the client and public tests. The experiment compares complete configurations. Ten development tasks, possible prior exposure to public tasks and the unverified model revision limit generalization. Shared-process grading assumes reviewed local workloads.

## Reproduction and status

- Run `make verify-results` to recompute the paired results from the public trials and check the reviewed card and trace. The public bundle omits model exchanges and private grading data.
- The archived run used host adapters and in-process accounting. The recorded commit does not reproduce the archived source digest. The original Docker image IDs are unavailable locally after rebuilding. A comparison using rebuilt images is separate from exact replay. Strict replay stops when tool output changes.
- Offline comparison with rebuilt images reproduced 54 of 60 original outcomes. All 30 Direct trials matched. For ReAct, 21 passes and three limit outcomes matched. Each repeat of `config_layers` and `stable_rank` diverged at event 14 on the result digest of `ls -la`. The archive contains hashes only for those tool results, so the differing fields are unknown. These six attempts have no new grade.
- New live experiments use a Docker gateway. The revised CLI and gateway have been tested with a simulated provider. A new live run, a pinned external agent and verification against a release tag remain outstanding.
- New runs preserve Python source, the dependency lockfile, provider finish reasons when available and explicit missing-output evidence. Historical scores and the public bundle are unchanged.
