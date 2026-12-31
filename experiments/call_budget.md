# Call-budget visibility ablation · ReAct vs budget-aware ReAct

**Question** — In both 8,192- and 16,384-token runs, ReAct solved all 30 trials on disk but stopped at call 10 on 8 of them while still invoking tools. Does explicitly telling ReAct its total and remaining model calls reduce over-budget stops and raise within-budget pass rate without hurting patch correctness?

## Controlled design

The [experiment plan](call_budget.yaml) isolates a single variable: `call_budget_notice`.

| Setting | `react` (control) | `react_budget` (treatment) |
| --- | --- | --- |
| Adapter and tools | `ReActAdapter` (`read_file`, `write_file`, `run_command`) | Identical |
| Call budget shown to model | No | Yes (total in system prompt + remaining calls after each tool turn, explicit final-call warning at 1 remaining) |
| Provider and model | Cerebras `qwen-3.8-27b`, temperature 0 | Identical |
| Output cap / trial token cap / call cap | 16,384 / 30,000 / 10 | Identical |
| Tasks, repeats, and schedule | 10 `coding/` development tasks, 3 repeats, seed 42 | Identical |
| Run ceilings | 750 upstream requests, 1,800,000 total tokens | Shared across both arms |

## Measurements

- **Primary outcome**: Within-budget pass rate per arm and paired difference (`react_budget - react`) in percentage points, with 95% task bootstrap percentile interval (10,000 draws, seed 42).
- **Secondary diagnostics**: Graded patch correctness (`correct`), `limit_exceeded` count with `max_model_calls`, distribution of model calls used, total prompt/completion/reasoning tokens (charging the extra notice tokens to `react_budget`), active time, and unresolved holds.

## Scope and limitations

- Both arms run interleaved inside one live Docker-gateway run so provider state and timing match as closely as possible.
- Reusing the ten development tasks keeps the study comparable with B1 and the 16K follow-up, but the task count remains small (`n = 10`) and cannot establish population-wide rankings.
- The provider supplies no stable model revision identifier, so revision remains unverified.
