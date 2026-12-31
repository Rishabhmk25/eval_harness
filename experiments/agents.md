# B1 Experiment Card · Descriptive Pilot (`experiments/agents.yaml`)

- **Question**: Under matched model (`qwen-3.8-27b` via `cerebras`, `max_output_tokens: 8192`), sampling (`temperature: 0`), token cap (`30,000`), and timeouts, how do `react` (iterative tool use) and `direct` (single-call baseline) compare on the ten original `coding/` development repairs?
- **Important capability label**: Until the external `mini-swe-agent` package is pinned and validated live, this frozen comparison pairs `react` (iterative tools) against `direct` (single-call, no iterative tools). Report the differing tool access explicitly and leave the external-agent B1 comparison pending.
- **Primary metric**: Equal-task-weight pass rate and paired difference `B - A` in percentage points with 95% task bootstrap percentile interval (`10,000` samples, seed `42`, provisional threshold `90%`).
- **Planned size**: 10 tasks × 3 repeats × 2 arms = **60 planned trials** (**30 pairs**).
- **Split**: `development` (separate from `practice` smoke/pilot and any future untouched `heldout` pack).
- **Frozen ceilings**: `max_attempts: 1`, `max_transport_attempts: 4`, `max_upstream_requests: 750`, `max_total_tokens: 1,800,000`.
- **Live execution**: Operator-approved only. Keep raw `runs/` private; export only allowlisted fields under `results/B1/<run_id>/`.
- **Limitations**: Ten independent tasks yield a wide descriptive interval; repeats capture within-task variation only. Shared-process pytest grading does not defend against hostile submissions.
