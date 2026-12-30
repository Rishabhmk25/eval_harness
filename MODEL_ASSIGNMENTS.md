1# Agent Eval Harness · Model assignments v2.6

Use with the [v2.6 build guide](BUILD_GUIDE.md). **Start with T0.1.1 using Gemini Helium.** Follow the [task list](#task-list) through T5.5 for the first résumé release. M6–M9 are optional extensions.

## What changed in v2.6

The same 59 parent IDs and model choices remain in place. The handoff checks now cover the [resource profile](BUILD_GUIDE.md#single-host-resource-profile), [one budget owner](BUILD_GUIDE.md#33-one-budget-owner), [recovery](BUILD_GUIDE.md#43-recover-an-interrupted-run) and [cost examples](BUILD_GUIDE.md#cost-planning). Use the existing task owners for these changes.

- **Helium** wires host test discovery, records provider metadata, prepares the descriptive pilot and builds a viewer that reads JSON directly.
- **Sol High** enforces file, grade and export boundaries. Check the grader against named fixtures and disclose the shared-process limitation.
- **Astra Medium** verifies termination evidence, retry accounting, replay, paired estimates and the exact coverage threshold.
- **Astra High** owns isolation, recovery, overlapping-run prevention and atomic reservations in the single gateway.

## How to read the assignments

The 59 original task IDs are unchanged. The 38 larger tasks contain 117 numbered steps. Another 21 tasks stand alone. That gives **138 separately assignable items**. A parent row with numbered steps adds no extra work to the count.

- When a row lists one model, it is the suggested owner for every step in that row. For mixed rows, the suffix gives the exact step range. For example, in T2.5, `.1–.4 Astra Medium` means GPT-6.3-Astra with Medium reasoning implements T2.5.1 through T2.5.4. Helium completes T2.5.5 and T2.5.6.
- Keep one writer per step. At a handoff, provide the diff, relevant contracts, passing tests and any unresolved failure. Continue in guide order.
- The counts include optional work and exclude separate reviews. They do not estimate token usage. T2.2.3 runs only for configured daily limits. T2.2.4 always applies. T3.4 is optional. Skip both T8.1 steps unless a measured viewer bottleneck warrants DuckDB. The operator controls live runs and release approval.

## Model key

Choose by the kind of failure the step must prevent. These assignments are recommendations based on the work involved. No head-to-head model evaluation was run.

| Step label | Model and reasoning | Responsibility | Through M5 | All items |
|---|---|---|---:|---:|
| Helium | Gemini Helium | Routine implementation, integrations, fixtures, presentation and UI | 77 | 102 |
| Sol High | Codex · GPT-6.2-Sol · High | File handling, grading controls, request validation and redaction | 10 | 11 |
| Astra Medium | Codex · GPT-6.3-Astra · Medium | Outcome accounting, replay and paired statistics | 11 | 11 |
| Astra High | Codex · GPT-6.3-Astra · High | Isolation, race conditions, recovery and budgets | 14 | 14 |
| **Total** | | | **112** | **138** |

Codex retains 36 items. The label combines the model with its reasoning setting. For example, T1.4d uses `gpt-6.2-sol` with `high` to verify a fixed set of grading rules. T2.5.4 uses `gpt-6.3-astra` with `medium` because the comparison must preserve trial identity across attempts, arms and missing data.

## Optional alternatives

Switch only when it helps with a specific problem. These options add no required tasks or review sessions.

| Situation | Optional selection | What to give it |
|---|---|---|
| A dashboard issue depends on layout or clipped content in T8.2 | GPT-6.1-Terra · Medium | Sanitized screenshots at two window sizes and the expected display |
| A reproducible race or resume failure needs a fresh diagnosis, or 6.3 Astra is unavailable | GPT-6.2-Astra · High | The smallest failing test, event order and expected invariant |
| You prefer to stay in Codex for a routine step such as T2.6 | GPT-6.2-Sol · Medium | The CLI contract, fixtures and expected exit codes |

Keep the current model when it already has useful context and passes the checks. If a defect spans several components, share the minimal failing case before escalating. Selecting a development model never changes the provider or model frozen into an experiment.

## Why these steps use Codex

| Task or step range | Selection | Failure to prevent |
|---|---|---|
| T1.1b | Astra High | An incorrect container policy can expose host resources. |
| T1.1c.2–.3 | Sol High | The collector must preserve exact bytes and reject oversized files. |
| T1.1d | Sol High | Unsafe path handling can write outside the intended workspace. |
| T1.1e | Astra High | A surviving child process could keep changing the submission. |
| T1.4a | Sol High | Only validated submission files may enter the grader. |
| T1.4d | Sol High | A missing test or malformed report can produce a false pass. |
| T1.4e | Sol High | Misclassifying broken infrastructure changes the failure rate. |
| T1.7.3–.4 | Astra Medium | A timeout must retain its outcome, and a partial record must never look complete. |
| T2.2.3–.4 | Astra High | Account locking and atomic admission always apply. Persist daily counters only for configured daily limits. |
| T2.3.3–.5 | Astra High | Interruption and concurrent resume can silently duplicate or lose trials. |
| T2.4 | Astra Medium | Replay must reproduce the selected attempt without spending live quota. |
| T2.5.1–.4 | Astra Medium | Wrong denominators or unmatched pairs can change the conclusion. |
| T3.3.3 | Sol High | A trace may contain secrets even when its summary looks safe. |
| T4.1b | Sol High | Invalid model or endpoint overrides must be rejected before dispatch. |
| T4.1c | Astra High | The single gateway must bind each credential to its own attempt. |
| T4.1d | Astra Medium | A transport retry changes upstream usage without creating another logical call. |
| T4.2 | Astra High | The network must isolate attempts while preserving the gateway route. |
| T4.3 | Astra High | Reservations, cancellation and crash recovery must preserve all three budget limits. |
| T5.5.3 | Sol High | A reviewed public trace must exclude private test data and secrets. |
| T9.1.1 | Sol High | Automated exports must enforce the same field allowlist at every depth. |

## Live checks and benchmark models

**B1 compares two agents using one fixed inference model.** Choose the benchmark model independently of the coding assistants. Pick one hosted model that passes the practice checks. For example, try `qwen/qwen4-35b-a3b` if your NVIDIA account exposes it. Verify its provider ID, tool support and usage fields. If it works, skip testing other candidates. Changing the model after B1 starts requires a separate study. B4 is optional.

Use synthetic inputs during development. Keep credentials, private test cases and raw traces out of prompts. The operator controls live calls and release approval. Keep the real key in the trusted client or gateway. Avoid concurrent work that consumes the same provider quota during timed runs.

| Step | Owner prepares | Operator runs |
|---|---|---|
| T1.8.3 | Helium · `harness/smoke.py` | One live palindrome attempt, up to four transmissions and 12,000 tokens |
| T2.1–T2.6 | Assigned M2 owners · `experiments/smoke.yaml` | Four offline trials, up to 80 logical calls across two attempts each and zero live calls |
| T4.4.3 | Helium · `experiments/pilot.yaml` | Probe up to 2 transmissions and 4,000 tokens. Pilot up to 20 more and 60,000 tokens. |
| T5.5 | Helium · B1 plan and verification, Sol High · sanitized release | B0 practice checks, then 60 planned B1 trials. Freeze both live ceilings first. |

## Review schedule

Use the acceptance checks as the default review. Inspect the evidence below at each milestone. A separate model session is optional. If a check fails, give the owner the smallest reproducer. For an independent review, use a fresh session with a different model and provide the contract, diff and test outputs.

| After | Evidence to inspect |
|---|---|
| T0.3 | Default collection includes only `tests/`. The host never collects task or image tests. |
| T1.1g | Resource controls, bounded Docker operations, cleanup, process termination and a tmpfs round trip. |
| T1.2 | Separate pack and split validation. Check trusted starter tests and reserved submission paths. |
| T1.4f | Matching manual and automated inventories. Missing reports and skipped controls are rejected. No general claim of resistance to forged reports. |
| T1.8 | Tool-call IDs, model identity evidence, distinct exit-137 cases and the four-transmission ceiling including retries. |
| T2.4 | Two workers cannot spend the last slot twice. Recovery leaves foreign resources intact. Replay leaves quota counters unchanged. |
| T2.5 | Independent arithmetic matches 50.0%, 66.7%, 0 pp and 5/6 coverage in both the raw summary and rendered report. |
| T3.1 | Plausible partial fixes fail hidden cases. For T3.2, start a fresh context with the specification before showing the reference implementation. |
| T4.4 | Single gateway, account lock, gateway restart, remaining token holds, network isolation, available resources and disk headroom. |
| T5.3 | Both agents have comparable tools, limits and observable usage. |
| T5.5 | Audit the study caps, 30 planned pairs, coverage and revision flags. Rebuild the descriptive result from sanitized records. |
| T6.3 | Runner-owned state resets per attempt. External CLI tool metrics remain unavailable. |
| T8.2 | Viewer works without DuckDB. Require measured justification for an optional index. |
| T9.1 | Nested fake secrets are absent from the export. Compare fields with the T5.5.3 allowlist. |
| T9.2 | Release claims match the reproducible table and include limitations. |

## Task list

### M0 · Reproducible setup

| ID | Task | Steps | Owner | Handoff check |
|---|---|---|---|---|
| T0.1 | [Scaffold](BUILD_GUIDE.md#task-t0-1) | .1–.3 | Helium | Clean install and scoped host discovery in pyproject.toml |
| T0.2 | [Images](BUILD_GUIDE.md#task-t0-2) | .1–.2 | Helium | Build before the transfer helper exists. Pin the grader config in the image |
| T0.3 | [CI](BUILD_GUIDE.md#task-t0-3) | .1–.2 | Helium | Run tests/ explicitly. Keep hidden and image tests out of default collection |

### M1 · One task, end to end

| ID | Task | Steps | Owner | Handoff check |
|---|---|---|---|---|
| T1.1a | [Lifecycle](BUILD_GUIDE.md#task-t1-1a) | Single | Helium | Bound client calls and label resources for recovery |
| T1.1b | [Isolation](BUILD_GUIDE.md#task-t1-1b) | Single | Astra High | Verify CPU, RAM, PIDs, tmpfs and offline isolation |
| T1.1c | [Transfers](BUILD_GUIDE.md#task-t1-1c) | .1–.3 | .1 Helium · .2–.3 Sol High | Rebuild both images with the new helper, then round-trip bytes |
| T1.1d | [File tools](BUILD_GUIDE.md#task-t1-1d) | Single | Sol High | Reject a symlink traversal at open time |
| T1.1e | [Deadline](BUILD_GUIDE.md#task-t1-1e) | Single | Astra High | No child survives a timeout |
| T1.1f | [Output](BUILD_GUIDE.md#task-t1-1f) | Single | Helium | Output stays bounded while both streams drain |
| T1.1g | [Self-check](BUILD_GUIDE.md#task-t1-1g) | Single | Helium | Run as a module again after T1.2 |
| T1.2 | [Types and loader](BUILD_GUIDE.md#task-t1-2) | .1–.5 | Helium | Validate split values, reserved outputs and canonical digests |
| T1.3 | [First task](BUILD_GUIDE.md#task-t1-3) | .1–.3 | Helium | Run both controls manually. Reference passes six, stub fails six |
| T1.4a | [Collect](BUILD_GUIDE.md#task-t1-4a) | Single | Sol High | Reject invalid output before grading |
| T1.4b | [Assemble](BUILD_GUIDE.md#task-t1-4b) | Single | Helium | Unlisted configuration never reaches grader |
| T1.4c | [Invoke](BUILD_GUIDE.md#task-t1-4c) | Single | Helium | Use trusted pytest config, fixed root and explicit hidden path |
| T1.4d | [Verify](BUILD_GUIDE.md#task-t1-4d) | .1–.2 | Sol High | Require exact test inventory and reject incomplete reports |
| T1.4e | [Classify](BUILD_GUIDE.md#task-t1-4e) | Single | Sol High | Separate a broken grader from a wrong submission |
| T1.4f | [Teardown](BUILD_GUIDE.md#task-t1-4f) | Single | Helium | Remove the grader even on timeout |
| T1.5 | [Inference](BUILD_GUIDE.md#task-t1-5) | .1–.4 | Helium | Test retry bounds and returned identity, drift and absent metadata |
| T1.6 | [ReAct](BUILD_GUIDE.md#task-t1-6) | .1–.3 | Helium | Use one injected ReAct adapter in both launch contexts |
| T1.7 | [One attempt](BUILD_GUIDE.md#task-t1-7) | .1–.5 | .1–.2 Helium · .3–.4 Astra Medium · .5 Helium | Classify by evidence, including three exit-137 cases |
| T1.8 | [Live compatibility check](BUILD_GUIDE.md#task-t1-8) | .1–.3 | Helium | Check harness/smoke.py with fakes before one manual live check |

### M2 · Repeatable experiments

| ID | Task | Steps | Owner | Handoff check |
|---|---|---|---|---|
| T2.1 | [Planner](BUILD_GUIDE.md#task-t2-1) | .1–.5 | Helium | Reject mixed splits. Check both live caps and B1/B2 arithmetic |
| T2.2 | [Quotas](BUILD_GUIDE.md#task-t2-2) | .1–.5 | .1–.2 Helium · .3–.4 Astra High · .5 Helium | Serialize reservations. Only .3 depends on daily caps |
| T2.3 | [Runner](BUILD_GUIDE.md#task-t2-3) | .1–.5 | .1–.2 Helium · .3–.5 Astra High | Reconcile abandoned resources and holds without touching active runs |
| T2.4 | [Replay](BUILD_GUIDE.md#task-t2-4) | .1–.4 | Astra Medium | Verify real offline playback costs zero provider quota |
| T2.5 | [Reporting](BUILD_GUIDE.md#task-t2-5) | .1–.6 | .1–.4 Astra Medium · .5–.6 Helium | Verify 0 pp and 5/6 provisional pairs. Test the 90% boundary |
| T2.6 | [CLI](BUILD_GUIDE.md#task-t2-6) | .1–.4 | Helium | Use synthetic CLI fixtures and test exit codes |

### M3 · Original tasks and observable behavior

| ID | Task | Steps | Owner | Handoff check |
|---|---|---|---|---|
| T3.1 | [Author the coding pack](BUILD_GUIDE.md#task-t3-1) | .1–.3 | Helium | You choose the bugs. Validate one repair at a time |
| T3.2 | [Task validation](BUILD_GUIDE.md#task-t3-2) | .1–.2 | Helium | Independently reject plausible partial fixes |
| T3.3 | [Events](BUILD_GUIDE.md#task-t3-3) | .1–.3 | .1–.2 Helium · .3 Sol High | Validate ordered observable events and redaction |
| T3.4 | [HumanEval pilot](BUILD_GUIDE.md#task-t3-4) | .1–.3 | Helium | Optional public importer on a pinned fixture |

### M4 · Inference gateway and isolation

| ID | Task | Steps | Owner | Handoff check |
|---|---|---|---|---|
| T4.1a | [Protocol](BUILD_GUIDE.md#task-t4-1a) | Single | Helium | Preserve tool IDs and usage |
| T4.1b | [Request policy](BUILD_GUIDE.md#task-t4-1b) | Single | Sol High | Bad requests never reach the upstream |
| T4.1c | [Identity](BUILD_GUIDE.md#task-t4-1c) | Single | Astra High | Enforce per-attempt identity and expiry |
| T4.1d | [Accounting](BUILD_GUIDE.md#task-t4-1d) | Single | Astra Medium | Journal one logical call and two transmissions for one retry |
| T4.1e | [Replay](BUILD_GUIDE.md#task-t4-1e) | Single | Helium | A replay miss stays offline |
| T4.2 | [Networks](BUILD_GUIDE.md#task-t4-2) | .1–.3 | Astra High | One gateway per run, isolated networks and scoped cleanup |
| T4.3 | [Enforce budgets](BUILD_GUIDE.md#task-t4-3) | .1–.3 | Astra High | Last-call race, crash recovery, token holds and both run caps |
| T4.4 | [Preflight](BUILD_GUIDE.md#task-t4-4) | .1–.3 | Helium | Check resources and drift. Separate probe and pilot limits |

### M5 · Multiple agents

| ID | Task | Steps | Owner | Handoff check |
|---|---|---|---|---|
| T5.1 | [CLI adapter](BUILD_GUIDE.md#task-t5-1) | .1–.2 | Helium | Scripted CLI success, crash and timeout |
| T5.2 | [Containerize ReAct](BUILD_GUIDE.md#task-t5-2) | .1–.2 | Helium | Run identical fixtures through the same adapter in both contexts |
| T5.3 | [External adapters](BUILD_GUIDE.md#task-t5-3) | .1–.3 | Helium | Pin one compatible external adapter first |
| T5.4 | [Compatibility matrix](BUILD_GUIDE.md#task-t5-4) | Single | Helium | Use sanitized capability observations only |
| T5.5 | [First résumé release](BUILD_GUIDE.md#task-t5-5) | .1–.4 | .1–.2 Helium · .3 Sol High · .4 Helium | Report B1 as descriptive. Regenerate the paired result offline |

### M6 · Failure analysis and tool tasks

| ID | Task | Steps | Owner | Handoff check |
|---|---|---|---|---|
| T6.1 | [Trace metrics](BUILD_GUIDE.md#task-t6-1) | .1–.2 | Helium | Publish metric numerators and denominators |
| T6.2 | [Diagnose outcomes](BUILD_GUIDE.md#task-t6-2) | Single | Helium | Separate heuristic flags from measured failures |
| T6.3 | [Tool pack](BUILD_GUIDE.md#task-t6-3) | .1–.3 | Helium | Trust runner-recorded actions and state for built-in ReAct only |
| T6.4 | [Expand only after validation](BUILD_GUIDE.md#task-t6-4) | .1–.2 | Helium | You review each new original task |

### M7 · Controlled experiments

| ID | Task | Steps | Owner | Handoff check |
|---|---|---|---|---|
| T7.1 | [Budget sweep](BUILD_GUIDE.md#task-t7-1) | Single | Helium | Only the declared budget changes |
| T7.2 | [One ablation](BUILD_GUIDE.md#task-t7-2) | .1–.2 | Helium | One reminder per trial, triggered by a real loop |
| T7.3 | [Extend selectively](BUILD_GUIDE.md#task-t7-3) | Single | Helium | Change one variable per comparison |
| T7.4 | [Trade-offs](BUILD_GUIDE.md#task-t7-4) | Single | Helium | Validate dominance and uncertainty labels |

### M8 · Offline dashboard

| ID | Task | Steps | Owner | Handoff check |
|---|---|---|---|---|
| T8.1 | [Analytics](BUILD_GUIDE.md#task-t8-1) | .1–.2 | Helium | Optional after measuring slow queries. Verify parity if enabled |
| T8.2 | [Viewer](BUILD_GUIDE.md#task-t8-2) | .1–.3 | Helium | Shared JSON analysis with no database dependency |
| T8.3 | [Demo](BUILD_GUIDE.md#task-t8-3) | .1–.2 | Helium | Use only approved synthetic records |

### M9 · Publish the evidence

| ID | Task | Steps | Owner | Handoff check |
|---|---|---|---|---|
| T9.1 | [Export](BUILD_GUIDE.md#task-t9-1) | .1–.2 | .1 Sol High · .2 Helium | Allowlisted export passes seeded-secret tests |
| T9.2 | [Verify](BUILD_GUIDE.md#task-t9-2) | .1–.2 | Helium | Reproduce the table and catch a modified record |
| T9.3 | [Release](BUILD_GUIDE.md#task-t9-3) | .1–.2 | Helium | You approve evidence, limitations and claims |

## Handoff prompt

> I selected [model and reasoning effort] for [full step ID or single task ID]. Implement only that item in the v2.6 build guide. Read sections 1–4, the parent task, earlier checks and relevant files. Apply the v2.6 limits and recovery rules. Record a conditional step as skipped if its trigger is absent. Preserve the interfaces and scoring rules. Use fake providers. Add the requested test and run the relevant regression tests. Report files changed, commands, results, skipped checks and the next step ID. Leave live calls and publication to the operator.

## Review prompt

> Review [task or range] against the v2.6 contracts without editing files. Report reproducible failures with file, line, expected behavior and the smallest test that exposes the issue. Separate missing evidence from observed failures. State what passed.
