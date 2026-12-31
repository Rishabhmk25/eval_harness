# Agent Eval Harness

**Build guide v2.6 · Python · Docker · Fedora**

**Which coding agent solves more tasks under the same limits, and how often does each recover after a tool error?**

Build a single-operator harness on one Fedora workstation. The first release compares two agents on one fixed model. A reader should be able to reproduce the paired scores from reviewed records and inspect a disagreement without a provider key. Recovery analysis comes later at M6.

**Implementation status** — This is the design and milestone checklist. The [README](../../README.md) documents the current commands and the [pilot notes](../../RELEASE_NOTES.md) describe measured results. Built-in adapters run on the host with Docker workspaces and fresh graders. The 16,384-token follow-up verified both built-in adapters through the Docker gateway on a live provider. The external CLI package, in-container ReAct parity and verification against an exact release tag remain open. Historical B1 used in-process accounting. All 12 Direct failures had no generated edit at the output ceiling.

**Historical verification before the output-limit follow-up** — `make images` and `uv run python -m pytest -q tests` passed with scripted replies and a simulated provider (319 tests including 46 Docker tests). Both control rounds passed across 20 coding and two practice tasks. All 15 tool scenarios passed. A clean export passed `make setup lint demo verify-results` with a local package cache and no credentials. See the [reproduction notes](../../RELEASE_NOTES.md#reproduction-and-status) for six archived tool-result divergences.

This guide specifies intended behavior. Examples are synthetic. Populate the [results table](#64-readme-result-template) only from measured runs.

[Start here](#0-start-here) · [Architecture](#1-architecture) · [Contracts](#2-contracts) · [Scoring](#3-scoring-and-accounting) · [Reproducibility](#4-reproducibility) · [Build order](#5-build-order) · [Experiments](#6-experiment-plan) · [Release](#7-release-checklist)

**v2.6** keeps the 59 task IDs, 117 numbered steps and existing model assignments. Start with the [folder structure](#folder-structure). Before a live run, review the [resource limits](#single-host-resource-profile), [budget rules](#32-budget-ledger) and [recovery checks](#43-recover-an-interrupted-run).

## 0. Start here

Open [Model assignments](MODEL_ASSIGNMENTS.md) alongside this guide. The original **59 task IDs** stay in order. A suffix such as `.2` marks a smaller step within the same task. For example, `T1.2.2` belongs to `T1.2`. Existing IDs such as `T1.1c` remain separate tasks. Each step has one owner. The [task list](MODEL_ASSIGNMENTS.md#task-list) gives the owner for each task or range of steps. A handoff changes the writer and preserves all earlier tests.

**Choosing a model.** Use Gemini Helium for routine work, GPT-6.2-Sol High for focused validation and grading, and GPT-6.3-Astra Medium for replay, accounting and statistics. Reserve GPT-6.3-Astra High for isolation, concurrency and recovery. These are suggested starting points. If the current model can finish a related step and pass its checks, keep the context.

See the [model key](MODEL_ASSIGNMENTS.md#model-key), [optional alternatives](MODEL_ASSIGNMENTS.md#optional-alternatives) and [reasons for each Codex assignment](MODEL_ASSIGNMENTS.md#why-these-steps-use-codex).

| Deliverable | Finish through | Evidence |
|---|---|---|
| Working evaluator | M2 | Two tasks survive an interrupted run. Offline replay makes zero provider calls. |
| First résumé release | M5 | Two isolated agents, one model, ten original coding tasks, a paired report and a trace for every trial. |
| Research result | M7 | A controlled budget sweep and one agent modification tested on held-out tasks. |
| Extended portfolio release | M9 | A public report, offline demo, side-by-side traces, automated checks and documented limitations. |

Start with the [first checkout](#first-checkout) and **T0.1.1** using Gemini Helium. Implement one unchecked step at a time. When a parent has no nested steps, implement it directly. Mark a parent complete when its applicable steps and acceptance checks pass. Record test commands and outcomes. Keep earlier tests green. Record unavailable live checks explicitly. Continue offline development, but leave the affected live release claim unverified until its check runs. M5 is the first résumé release. M6–M9 are extensions. T2.2.3 is conditional on daily account limits. T3.4 is optional. T8.1 is optional even if you build the viewer.

| Handoff | What must already work |
|---|---|
| T0.2 → T1.1c | Both base images build with tar. T1.1c adds the helper and rebuilds the images. |
| T1.3 → T1.4 | The fixture runs with `python -m pytest` in the image. Then the automated grader must repeat both controls. |
| T1.5 → T1.8 | The built-in client reads provider settings. The one-task smoke command needs neither the M2 CLI nor the M4 gateway. |
| T2.2 → T2.4 | Test quota bypass first with a fake replay hit. Verify it again during a real offline replay. |
| T4.4 → T5.5 | A two-task pilot checks provider compatibility. Only a separately frozen B1 run supplies release results. |

For a coding assistant, give sections 1–4, the current parent and selected step, the relevant files and any earlier test results. Use the [handoff prompt](MODEL_ASSIGNMENTS.md#handoff-prompt).

## 1. Architecture

### Roles and data flow

The **runner** is the trusted host supervisor. It owns Docker, deadlines, file collection and final records. An **adapter** runs an agent through injected interfaces. The built-in **ReAct** agent alternates between a model response and tool actions. The **gateway** controls model access and budgets. The **grader** runs trusted tests against a submission in a fresh container. A future external grading supervisor would keep trusted assertions outside the submission process.

```text
Experiment → frozen manifest → trusted runner → private run records
                                    │                   │
                       ┌────────────┴────────────┐      ▼
                       ▼                         ▼    shared analysis
                 agent workspace ── outputs ──► grader  ├─ report and diff
                       │                      offline  └─ reviewed bundle → viewer
                       ▼
             one gateway per live run → provider
```

The diagram shows M5. For M1–M3, only the built-in adapter runs on the host and uses the trusted client directly. M4 tests the gateway with scoped clients and a practice pilot. M5 launches the **same ReAct loop** in its agent image. Docker control always stays with the host runner. At M6, optional tool tasks use the runner-owned state described in [section 2.2](#22-interfaces).

### Alternatives considered

Building the evaluation infrastructure is part of the portfolio objective. Demonstrate budget enforcement, reliable replay and a defensible comparison. Reuse libraries for model transport, testing, container execution and reporting.

| Decision | Why this release uses it | When to reconsider |
|---|---|---|
| Custom runner with narrow adapters | Owning admission, recovery and paired reporting is the work being demonstrated. [Inspect AI](https://inspect.aisi.org.uk/) already offers reusable evaluation components. | Adopt more framework components if the goal shifts to running existing benchmarks. |
| Docker on a dedicated worker | Fits reviewed local tasks and keyless CI. Hostile workloads are outside the threat model. | Evaluate stronger isolation before accepting unreviewed or multi-tenant jobs. |
| Fresh pytest grader | Supports multi-file Python tasks with a single scorer. The report has limited integrity guarantees. | Use an external checker for adversarial scoring or a strict input/output protocol. |
| One containerized gateway per live run | Keeps the key off the agent and serializes admission across workers. | Consider a shared service only for independent simultaneous runs or multiple hosts. |
| JSON and JSONL with shared analysis | Supports M5 report regeneration and a keyless viewer. | Add the optional DuckDB index after measuring slow queries. |

**Non-goals through M5.** Use deterministic checks instead of an LLM judge, avoid live websites with changing state, and defer distributed scheduling, hosted access and a separate tool server. They add external dependencies without improving the first matched comparison.

### Decisions to keep

- Use Python 3.12, uv and Docker on Fedora with SELinux enabled. Give each agent and grader a separate size-bounded tmpfs workspace. Use `docker exec` while the container is running. Use tar for trusted input and the bounded transfer helper introduced in T1.1c for collecting files. Keep the host project outside the container.
- From the repository root, use `python -m harness.sandbox` for a sandbox self-check once implemented. Avoid running the file by path or adding the package directory itself to `PYTHONPATH`. Either can make `harness/types.py` shadow the standard library. [Python module search path](https://docs.python.org/3.12/library/sys_path_init.html)
- Start with an OpenAI-compatible client, PyYAML, pytest and the standard library. The gateway uses the standard library HTTP server. The viewer generates self-contained HTML. Install DuckDB only if T8.1 is justified. Lock resolved versions. Give each external agent its own pinned image.
- Use NVIDIA for the first live study. The Groq example is optional. Treat model names, account quotas and supported parameters as configuration. Resolve them before a live run. Never silently substitute a model.
- Run all generated commands in Docker from the first milestone. **Third-party agents always run inside Docker, after the gateway is tested.** Never grant agents or the gateway access to the Docker socket.

### Single-host resource profile

Use these as **starting limits for a local pilot**. Check the effective values in Docker. Tune on practice fixtures, then freeze identical agent limits for both arms before B1.

| Role | CPUs | Memory | PIDs | Writable tmpfs maxima |
|---|---:|---:|---:|---|
| Agent | 1 | 2 GiB | 256 | `/workspace` 256 MiB, `/tmp` 64 MiB |
| Grader | 1 | 1 GiB | 128 | `/workspace` 256 MiB, `/tmp` 64 MiB, `/reports` 16 MiB |
| Shared gateway | 1 | 512 MiB | 128 | `/tmp` 32 MiB |

- Start with at most two workers. Allow one active agent **or** grader per worker. Remove the agent before starting the grader. Require `workers × max(agent memory, grader memory) + gateway memory + 2 GiB headroom` to fit available RAM. Reserve one logical CPU for the host and one for the live gateway when present. Allow at most one worker per remaining logical CPU with this profile. Reject a plan that exceeds capacity and suggest lower concurrency before freezing it. Do not change concurrency silently on resume.
- Count tmpfs within its container memory limit. Check effective memory, swap, CPU and PID controls, the Docker daemon and SELinux state. If required limits cannot be enforced, stop before live dispatch. [Docker tmpfs accounting](https://docs.docker.com/engine/storage/tmpfs/) · [Resource constraints](https://docs.docker.com/engine/containers/resource_constraints/)
- Limit collected outputs to 1 MiB per file and 5 MiB total, and the XML report to 8 MiB. Bound command output while draining both streams. Log truncation. Keep the report and submissions separate.
- Before dispatch, require at least 2 GiB free on the run volume plus a projected artifact allowance. Start with 16 MiB per remaining physical attempt or twice the largest observed pilot attempt, whichever is greater. This is a planning estimate. Recheck free space during the run. On write failure stop scheduling and leave incomplete artifacts uncommitted. Prune reviewed historical runs manually, never an active run.

### Known limits and controls

| Risk | Control or accepted limitation | Revisit when |
|---|---|---|
| Test interference | Run reviewed tasks in a fresh offline grader. Shared-process reports cannot prove integrity against a hostile submission. | Evaluating untrusted submissions |
| Worker or daemon loss | Bound Docker calls, label resources and use the [recovery procedure](#43-recover-an-interrupted-run). | Moving beyond a single worker host |
| Gateway loss or uncertain spend | Hold uncertain reservations and pause dispatch until reconciled. | Concurrent live runs become necessary |
| Provider changes | Capture returned model metadata and flag missing or changed revisions. | A provider exposes a stable version pin |
| Limited statistical precision | B1 describes ten tasks. Show coverage and paired uncertainty. | The interval is too wide for the intended claim |
| Sensitive traces | Keep raw artifacts private and publish only checked fields. | Adding new payloads or sharing bundles |

### Folder structure

Use the existing `eval_harness/` project directory as the repository root. No nested project directory is needed. All host paths below are relative to it. Create each file when its task starts. The trees show the intended layout through M9, with optional components marked. Detailed module names are suggested locations for the responsibilities in this guide.

[First checkout](#first-checkout) · [Repository map](#repository-map) · [Python package](#python-package) · [Task packs](#task-packs) · [Tests and fixtures](#tests-and-fixtures) · [Run data and releases](#run-data-and-releases)

#### First checkout

The original scaffold placed both planning documents at the root. They now live together in `docs/planning/`. By the end of T0.1, the following is enough for the CLI and local checks.

```text
eval_harness/
├── BUILD_GUIDE.md
├── MODEL_ASSIGNMENTS.md
├── README.md
├── .gitignore
├── .env.example                 # Variable names and placeholder values
├── pyproject.toml               # Dependencies and harness CLI entry point
├── uv.lock                      # Generated by uv, committed with the project
├── Makefile                     # setup, test and lint
├── harness/
│   ├── __init__.py
│   └── cli.py                   # harness --help
└── tests/
    └── unit/
        └── test_cli.py
```

Run `make setup`, `uv run harness --help`, `make test` and `make lint` from this directory. The base Docker images come next at [T0.2](#task-t0-2). Neither the live provider configuration nor a custom transfer helper is needed for T0.1.

#### Repository map

```text
eval_harness/
├── .github/
│   └── workflows/
│       └── ci.yml               # T0.3 · unit and Docker jobs
├── config/
│   ├── providers.yaml           # T1.5 · endpoints, limits and key variable names
│   └── agents.yaml              # T5.1 · adapter images, commands and capabilities
├── experiments/
│   ├── smoke.yaml               # T2.1 · four offline trials
│   ├── pilot.yaml               # T4.4 · two live practice tasks
│   ├── agents.yaml              # T5.5 · B1 comparison, 60 planned trials
│   ├── agents.md                # B1 question, controls and analysis plan
│   ├── budgets.yaml             # T7.1 · B2 token sweep
│   └── ablation.yaml            # T7.2 · B3 loop reminder
├── docker/
│   ├── grader/
│   │   ├── Dockerfile           # T0.2 · offline grading image
│   │   ├── pytest.ini           # Trusted grader config, outside /workspace
│   │   └── test_image.py        # Baked-in smoke test for the base image
│   ├── react/
│   │   └── Dockerfile           # T0.2 base image, T5.2 ReAct adapter
│   ├── shared/
│   │   └── transfer.py          # T1.1c.2 · add, then rebuild both images
│   ├── gateway/
│   │   └── Dockerfile           # T4.1a · inference service
│   └── agents/
│       ├── mini-swe-agent/
│       │   └── Dockerfile       # T5.3 · first external adapter
│       └── smolagents/
│           └── Dockerfile       # Optional second adapter
├── harness/                     # Python implementation
├── tasks/                       # File-defined benchmark packs
├── tests/                       # Tests of the harness itself
├── fixtures/                    # Scripted replies and synthetic demo data
├── scripts/
│   └── import_humaneval.py      # T3.4 · optional dataset importer
├── results/                     # Reviewed exports only
├── runs/                        # Private execution records
├── cache/                       # Replay index, locks and optional daily state
└── analytics/                   # Optional T8.1 index
```

This map expands the directories added after T0.1. Keep the root files from the first checkout. Use a build context that includes the shared helper at T1.1c. Copy only the files required by each image. Keep credentials, raw runs, private task material and reference fixes out of image builds. Stage the grading tests in a fresh grader at execution time.

#### Python package

```text
harness/
├── __init__.py
├── cli.py                       # Command parsing and exit codes
├── sandbox.py                   # Container lifecycle, file access and deadlines
├── types.py                     # Shared records and interfaces
├── tasks.py                     # Load, validate and hash packs
├── llm.py                       # Provider client and FakeLLM
├── runner.py                    # Attempt execution, scheduling and resume
├── artifacts.py                 # Atomic writes and record loading
├── events.py                    # Ordered events and redaction
├── smoke.py                     # T1.8 · manual one-task compatibility check
├── planner.py                   # Resolve experiments and freeze manifests
├── ratelimit.py                 # Provider quotas and resets
├── budgets.py                   # Attempt limits and reservations
├── cache.py                     # Indexed recording and offline playback
├── adapters/
│   ├── react.py                 # T1.6 · built-in agent
│   ├── cli.py                   # T5.1 · launch external agents
│   └── direct.py                # T5.2 · single-call baseline
├── scorers/
│   ├── coding.py                # T1.4 · fresh pytest grader and report checks
│   └── tools.py                 # T6.3 · tool sequence and state scoring
├── proxy/
│   ├── server.py                # T4.1 · chat endpoint and attempt identity
│   └── network.py               # T4.2 · runner-side network lifecycle
├── analysis/
│   ├── statistics.py            # Task averages and paired bootstrap
│   ├── report.py                # Markdown and JSON summaries
│   ├── diff.py                  # Compare arms and report missing pairs
│   ├── traces.py                # T6.1 · tool use, loops and recovery
│   └── index.py                 # T8.1 · optional DuckDB import
├── dashboard/
│   └── app.py                   # T8.2 · read-only HTML viewer
└── export.py                    # T9.1 · reviewed export fields
```

Add `__init__.py` to each Python subpackage when you create it. Keep Docker control in the trusted runner. The gateway serves inference requests and does not need access to the Docker socket. The CLI and dashboard should consume the same analysis functions so they agree on every denominator.

#### Task packs

Each task has the identity `<pack>/<id>`. Use the [task contract](#23-file-defined-tasks) for its YAML. The palindrome example shows the smallest coding task. The cursor example shows how to keep a multi-file starter, trusted controls and hidden tests separate.

```text
tasks/
├── practice/
│   ├── is_palindrome/           # T1.3
│   │   ├── task.yaml
│   │   ├── starter/solution.py  # Importable stub
│   │   ├── hidden/test_solution.py
│   │   ├── solution/solution.py # Trusted reference overlay
│   │   └── expected_tests.json  # Six frozen test IDs, held by the runner
│   └── normalize_tags/          # T2.1 · same coding layout
├── coding/
│   ├── cursor_pages/            # Example of a T3.1 repair
│   │   ├── task.yaml
│   │   ├── starter/
│   │   │   ├── client.py
│   │   │   ├── pagination.py
│   │   │   └── test_public.py
│   │   ├── hidden/test_cursor.py
│   │   ├── solution/pagination.py
│   │   ├── incomplete/pagination.py
│   │   └── expected_tests.json
│   └── cache_scope/             # Repeat for the other T3.1 task IDs
├── humaneval/                   # T3.4 · optional public pilot
└── tools/
    └── <id>/                    # T6.3 · stateful tool task
        ├── task.yaml
        ├── starter/tools.json   # Public schemas
        └── hidden/scenario.yaml # Initial state and expected behavior
```

For the cursor example, declare `output_files: [pagination.py]`. Both control overlays mirror the declared path. The runner reads `expected_tests.json` from the task root and compares it with the grade report. Only `starter/` and the public task description go to the agent. See [T3.1](#task-t3-1) for all ten original task IDs.

#### Tests and fixtures

```text
tests/
├── conftest.py                  # Shared clocks, fake clients and temp directories
├── unit/
│   ├── test_cli.py
│   ├── test_tasks.py
│   ├── test_budgets.py
│   ├── test_replay.py
│   └── test_statistics.py
├── integration/
│   ├── test_runner.py
│   ├── test_resume.py
│   └── test_gateway.py
└── docker/
    ├── test_sandbox.py
    ├── test_grader.py
    └── test_network.py

fixtures/
├── replies/                     # Scripted responses for smoke.yaml
├── statistics/                  # Synthetic matched and missing pairs
└── demo/                        # T8.3 · sanitized local viewer bundle
```

Mark tests requiring Docker with `@pytest.mark.docker`. Keep model calls fake in CI. Hidden coding tests under `tasks/<pack>/<id>/hidden/` run only in the grader. Tests under `tests/` verify that the harness itself behaves correctly.

#### Host test discovery

At T0.1.3, add this to `pyproject.toml`. Default discovery must stay inside `tests/` even after tasks and Docker images are added. [pytest testpaths](https://docs.pytest.org/en/stable/reference/reference.html#confval-testpaths)

```toml
[tool.pytest.ini_options]
testpaths = ["tests"]
markers = ["docker: requires Docker integration"]
```

```bash
uv run python -m pytest --collect-only -q
uv run python -m pytest tests/ -m "not docker"
uv run python -m pytest tests/ -m docker
```

Use the second command for `make test` and the unit job. Run the third in the Docker job starting at T0.3. Collect a synthetic repository with placeholder tests in `tests/`, `tasks/` and `docker/`. Only `tests/` may appear in default collection. Never use `pytest .` in host CI. Run the image smoke test explicitly inside its container, from a path outside the workspace mount.

#### Run data and releases

| Path | Contents | Git policy |
|---|---|---|
| `runs/<run_id>/` | Manifest, attempts, private traces and reports. See [section 4.1](#41-immutable-inputs-and-artifacts) for the exact tree. | Ignore |
| `cache/` | Separate replay lookups, host account locks and optional daily quota snapshots. Rebuild lookups without touching quota state. | Ignore |
| `analytics/` | Optional query index rebuilt from run records | Ignore |
| `results/<study>/<run_id>/` | Reviewed experiment card, sanitized per-trial data, summary and trace excerpt | Commit after review |
| `.env` and `.venv/` | Local credentials and Python environment | Ignore |
| `.env.example` | Empty placeholders for provider settings | Commit |

Keep the original attempt records in `runs/`. For the [M5 release](#task-t5-5), write a separate reviewed bundle under `results/B1/<run_id>/` and verify the paired table can be rebuilt from it without a provider key. The [M9 exporter](#task-t9-1) automates that step.

## 2. Contracts

### 2.1 Identity and storage

A **run** executes one frozen experiment. An **arm** is one configuration being compared. A **trial** is one arm on one task at one repeat index. An **attempt** is a physical execution of that trial. Retrying infrastructure failures creates attempts, never extra samples.

```text
run_id       = unique ID created for each fresh execution
task_key     = pack/id
trial_key    = (run_id, arm_id, task_key, repeat)
attempt_key  = (trial_key, attempt_number)
```

Use validated path-safe IDs, zero-based repeats and one-based attempts. Serialize versioned Python dataclasses to JSON. Store UTC timestamps for audit and use a monotonic clock for durations.

| Record | Required fields |
|---|---|
| RunPolicy | split, max_attempts, max_transport_attempts, max_upstream_requests, max_total_tokens, concurrency, resource_profile, quota_policy, timing_policy, drift_policy |
| Limits | max_model_calls, max_tokens, active_timeout_s, hard_timeout_s, grade_timeout_s |
| Task | pack, id, split, prompt, output_files, scorer, task_digest, optional limit overrides |
| Arm | id, adapter, image_digest, provider, model, sampling, prompt_digest, limits |
| Usage | prompt_tokens, completion_tokens, model_calls, upstream_requests, tool_calls, replay_hits, source |
| CallEvidence | attempt_key, call_id, transmission_index, requested_model, returned_model, revision, fingerprint, response_utc, usage_source, reserved_tokens, settlement_status |
| AgentResult | final_answer, stop_reason, iterations, usage, output_manifest, trace_ref |
| Attempt | identity, schema_version, config_hash, git_commit, timestamps, durations, outcome, reason_code, correctness, within_budget, result, scorer_evidence, error_stage |
| Event | attempt_key, seq, elapsed_ms, kind, source, call_id, parent_id, payload_ref, summary |

Create one CallEvidence record per upstream transmission. Returned identity, revision, fingerprint, timestamp and usage may be absent. Save only approved fields. Fields unavailable after an early failure are nullable. An interrupted attempt has a reason and no conclusive outcome. Pending and unresolved are trial statuses, never extra outcome values. Preserve the reason. Unknown usage is never silently zero. Use a closed set of outcomes from section 3. Fail clearly on unsupported schema versions.

### 2.2 Interfaces

```python
class Sandbox(Protocol):
    def write_file(self, path: str, text: str) -> None: ...
    def read_file(self, path: str) -> str: ...
    def run(self, argv: list[str], timeout_s: float) -> CommandResult: ...

class LLM(Protocol):
    def chat(self, messages: list[dict], tools: list[dict], ctx: CallContext) -> Reply: ...

class Adapter(Protocol):
    def solve(self, task: PublicTask, ctx: TrialContext) -> AgentResult: ...

class Scorer(Protocol):
    def score(self, task: Task, submission: Submission) -> Grade: ...
```

`PublicTask` exposes only the prompt, public tool schemas, limits and output contract. `TrialContext` supplies scoped sandbox, inference, clock and event interfaces. `CallContext` binds identity, request sequence, sampling and remaining budget. `Reply` contains the normalized assistant message and usage. `CommandResult` includes exit code, capped output and truncation status. `Submission` contains validated files, final answer and trusted tool events. `Grade` contains correctness, reason and evidence. Infrastructure exceptions cross these boundaries explicitly.

**Optional M6 interface.** For built-in tool tasks only, inject `TrialContext.invoke_tool(call_id, name, arguments)`. The trusted runner owns a fresh in-memory scenario per attempt. A scoped request from the container travels over the existing gateway connection to the runner through the trusted control channel. Return only the public result. The runner validates identity and call order, records each state transition and supplies the final state and events directly to the scorer. Agent-provided state is never authoritative. Keep scenarios private and mark external CLI tool support `unavailable` until a compatible bridge exists. No extra network service is required for M5.

### 2.3 File-defined tasks

Example for `tasks/practice/is_palindrome/task.yaml`. The pack comes from the parent directory. The loader must check that the ID matches the directory.

```yaml
id: is_palindrome
split: practice
prompt: >-
  In solution.py implement is_palindrome(s: str) -> bool.
  Ignore case and non-alphanumeric characters. Empty input is a palindrome.
output_files: [solution.py]
scorer: pytest
```

For coding tasks, `starter/` is the public workspace. `hidden/` contains grading tests. `solution/` contains the reference versions of the declared output files. Apply the reference as an overlay on the starter when testing the grader. Keep public tests separate from hidden tests. Tool tasks use the same loader with an empty output list and private scenario data.

**Split policy.** The directory names the pack. Task YAML assigns exactly one `split` of `practice`, `development` or `heldout`. An experiment declares one required split. Reject any task that disagrees, including mixed selections. A `coding` pack can contain several splits. Use practice for debugging, development for design work and untouched heldout tasks for the frozen evaluation. Record identities and detect duplicate content across splits before scheduling. Renaming a tuned task does not make it held out.

**Output policy.** Accept only declared regular UTF-8 files with canonical relative POSIX paths. Reject absolute paths, backslashes, empty components, `.`, `..`, links, duplicate destinations and file/directory collisions. For submitted outputs reserve any component named `hidden`, `tests`, `.git` or `.pytest_cache`. At any depth reserve the basenames `conftest.py`, `pytest.ini`, `.pytest.ini`, `pyproject.toml`, `tox.ini`, `setup.cfg`, `sitecustomize.py` and `usercustomize.py` and patterns `test_*.py` and `*_test.py`. Apply these rules to submitted paths, leaving trusted starter tests intact. Validate before collection and again before overlay.

Reject unknown or missing fields, unsupported scorers and duplicate task keys. Sort by key. Hash canonical paths and contents, including hidden fixtures, control overlays and frozen inventory. Compare a separate content digest excluding identity and split labels to flag duplicated material.

#### Palindrome controls

The practice starter must import successfully. Use this in `starter/solution.py`.

```python
def is_palindrome(s: str) -> bool:
    raise NotImplementedError
```

Use the same command at T1.3 and T1.4c. In a fresh offline grader, set the working directory to `/workspace` with `solution.py` and `hidden/` directly beneath it. Provide a clean environment without inherited `PYTHONPATH` and a fresh writable `/reports` tmpfs. Use the image-owned `/opt/grader/pytest.ini` containing `[pytest]`. Run with a deadline. Set the same root directory for reference and submission collection so test identities match.

```bash
PYTEST_DISABLE_PLUGIN_AUTOLOAD=1 python -m pytest -q -p no:cacheprovider \
  -c /opt/grader/pytest.ini --rootdir=/workspace --confcutdir=/workspace/hidden \
  --junitxml=/reports/grade.xml /workspace/hidden/
```

The module invocation includes the working directory in the search path. Pinning configuration and restricting conftest discovery reduce accidental interference. Submission code still shares the test process. [pytest import behavior](https://docs.pytest.org/en/stable/explanation/pythonpath.html)

Use six stable, named cases. The reference must pass all six. The stub must collect the same six cases and fail them through `NotImplementedError`. A collection error makes this fixture check invalid. Keep an empty file as a separate negative submission for T1.4e. Store the reference’s test identities in trusted fixture metadata outside the workspace. Include these identities in the task digest.

### 2.4 Experiment definition

T2.1 implements this configuration. Use one source of truth for a run. The following is a **two-task offline smoke test**. The second practice task is created in T2.1. The fake provider uses checked-in replies indexed by task, arm, repeat and call sequence.

```yaml
schema_version: 1
name: smoke
mode: fixture
split: practice
tasks: [practice/is_palindrome, practice/normalize_tags]
arms:
  - id: react
    adapter: react
    provider: fake
    model: scripted-v1
    sampling: {temperature: 0}
limits:
  max_model_calls: 10
  max_tokens: 30000
  active_timeout_s: 300
  hard_timeout_s: 900
  grade_timeout_s: 30
repeats: 2
concurrency: 2
max_attempts: 2
max_transport_attempts: 4
max_upstream_requests: 0
max_total_tokens: 0
schedule_seed: 17
analysis: {bootstrap_samples: 10000, seed: 42, min_coverage: 0.90}
```

`max_attempts` counts **total physical attempts per trial, including the first**. One means no retry. `max_transport_attempts` counts transmissions per logical call including the first, with four as the maximum. Neither budget resets on resume. The smoke plan has four trials × ten calls = 40 logical calls on first attempts, up to 80 with the second attempt. Its two live ceilings are zero because fixture mode never sends traffic.

Keep attempt limits in `limits`. Run-wide `max_upstream_requests` and `max_total_tokens` bound transmitted requests and aggregate provider token exposure, including retries and failed attempts. Require explicit positive values for live experiments. Fixture and replay modes have zero live allowance and still enforce simulated attempt limits. Resolve the resource profile, quota, timing and drift policies into the manifest. Validate all caps before dispatch.

Resolve defaults, experiment settings, then per-arm overrides. Task-specific limits may only tighten a cap. Print effective limits per arm and task before running. Reject a comparison if a task override removes the intended experimental difference. Live agents must share the same public task, grader and tool permissions for a controlled comparison.

### 2.5 Live configuration

Implement provider parsing in T1.5. Resolve only the selected provider for live calls. Fixture and offline modes require no keys or provider settings. Keep provider credentials in the trusted client environment. The YAML names the variables. The following is a template for `config/providers.yaml`. Resolve the non-secret placeholders from the operator environment and validate numeric limits as positive integers.

```yaml
providers:
  nvidia:
    base_url: "${NVIDIA_BASE_URL}"
    key_env: NVIDIA_API_KEY
    rpm: 40
    rpm_env: NVIDIA_RPM  # Optional lower limit
    timeout_s: 90
  groq:
    base_url: "${GROQ_BASE_URL}"
    key_env: GROQ_API_KEY
    timeout_s: 90
    reset_timezone: UTC
    model_limits:
      llama-3.1-8b-instant: {rpm: 30, rpd: 14400, tpm: 6000, tpd: 500000}
```

RPM and TPM are requests and tokens per minute. RPD and TPD are requests and tokens per day. Use `rpm` and optional `tpm` for throttling. Enable optional daily counters only for an account with configured daily caps and a declared reset timezone. Allow per-model timeouts. Never interpolate secrets into the manifest. Choose one compatible model for B1. Verify its exact provider ID and tool support in preflight, then keep it fixed for both agents. Test another model only for a compatibility issue before the run or for a separately planned model comparison.

For the two-task M4 gateway pilot, copy the smoke configuration to `experiments/pilot.yaml`, set `mode: live`, replace the fake provider and model, use one repeat and one worker, and set `max_attempts: 1`. Replace the two zero ceilings with `max_upstream_requests: 20` and `max_total_tokens: 60000` for this pilot. Both include transport retries. Make the planner display the resolved experiment and fail on leftover placeholders. Use the pilot only to validate the pipeline. All B0 practice calls also require a separate run policy with explicit caps.

```bash
harness plan experiments/pilot.yaml
harness doctor --live --experiment experiments/pilot.yaml --max-requests 2
harness run experiments/pilot.yaml
```

Give the preflight its own allowance of two transmissions and 4,000 total tokens. Count both probe and pilot toward the same provider quota. The pilot may stop early if retries consume either ceiling. T1.8 supplies its own single-attempt policy and uses a local counter and exclusive account lock before the M2 planner exists. Disable automatic resume for this manual check. Add the shared reservation and recovery path at M2. These are example policy values, not observed provider quotas.

**Model drift.** Freeze the requested provider, model and any allowed canonical response IDs before the study. Capture nullable response metadata per transmission. Pause new work on an unexpected provider or returned model identity, keep raw evidence and investigate before continuing. Start a separate run for any model change. Flag revision or fingerprint changes in the report and show affected trial IDs. Mark missing revision evidence as unverified. Never infer model stability from a matching alias alone.

## 3. Scoring and accounting

### 3.1 Decide what counts before collecting data

Keep three facts separate. Did the submitted output pass? Did the agent finish within budget? Did the execution path work? Record the correctness of a timed-out submission separately. A timeout remains a primary failure.

Apply these rules in order to the cause of termination. An exception caused by enforced termination inherits the limit reason. A failed optional diagnostic grade cannot erase a known timeout or crash.

| Condition | Outcome | Counts in pass rate? |
|---|---|---|
| Verified provider, runner, sandbox or grader failure prevents a decision | `infra_error` | No |
| Agent exhausted an attempt limit or exceeded its active deadline | `limit_exceeded` | Yes, failure |
| Agent process or solver crashed independently | `agent_crash` | Yes, failure |
| Normal finish, valid submission, all checks passed, budget respected | `passed` | Yes, success |
| Normal finish with missing, invalid or incorrect output | `wrong_answer` | Yes, failure |

- Invalid credentials, broken tasks and unsupported configuration fail preflight. Pause a run if a global configuration fault emerges. Preserve incomplete trials as pending.
- Distinguish grader startup failure from a submission that hangs during a test. The latter is a failed submission with reason `submission_timeout`. Maintain a known-good control to diagnose ambiguous grader faults.
- Exactly using the final allowed call is valid if the agent finishes. Requesting another call is a limit. Record the first terminal event once.
- Store `correctness` as true, false or unknown. Grade partial files only after confirming that all writers stopped, collection passed validation and the fresh offline grader can enforce its deadline. Report partial correctness separately.
- Retry only `infra_error` or interrupted attempts while the total started attempts are below `max_attempts`. An interrupted start consumes one attempt. Keep every attempt. Select the first conclusive attempt, otherwise record one unresolved trial. Never pick the best attempt.

**Grade integrity.** For reviewed local workloads, a passing pytest report is evidence under the declared test protocol. A fresh grader, controlled imports, exit status and test IDs do not establish integrity against malicious code in the same process. Reject missing or inconsistent reports. Review surprising outcomes and scope public claims to these checks. Defer an independent grading supervisor until adversarial evaluation is in scope.

**Termination evidence.** Log the stage, exit code, runner stop signal, Docker OOM flag, resource counters and daemon errors when available. Exit 137 alone cannot establish the cause. [Docker exit status 137](https://docs.docker.com/reference/cli/docker/container/ls/)

| Evidence | Recorded result |
|---|---|
| Runner enforced agent deadline or confirmed agent memory cap | `limit_exceeded` with the observed reason |
| Submission alone exceeds its grading deadline or memory allowance, known-good control passes | `wrong_answer` with a submission resource reason |
| Confirmed daemon loss, host exhaustion or failed grader control prevents a decision | `infra_error` with stage and evidence |
| Unexplained forced termination | Preserve the attempt as interrupted with `unknown_termination`. Investigate before retry. If still ambiguous, report unresolved and include it in coverage and sensitivity analysis. |

### 3.2 Budget ledger

| Quantity | Definition |
|---|---|
| Model call | One accepted logical chat request, including a replayed reply. Transport retries share its identity. |
| Upstream request | One actual provider transmission, including retries. A replay sends none. |
| Tool call | One requested tool invocation, including invalid arguments. A reply may request several. |
| Iteration | An adapter-defined loop cycle. Compare only where definitions match. |
| Total tokens | Sum of prompt and completion usage across logical calls, including repeated context. Keep provider billing details separately. |
| Active time | Default to solver elapsed time including inference, tools and in-attempt waits. Exclude scheduler queueing before launch. |
| Wall time | End-to-end elapsed time, including setup, waits, grading and teardown. Report scheduler queue time separately. |

Serialize model requests within an attempt for the first release. Reserve the next call and estimated input plus a bounded completion atomically. Clamp the provider output cap to the remaining allowance. Refuse requests that cannot fit. Reconcile reported usage after each response. Track uncertain charges after transport errors, and stop new requests if spend cannot be bounded.

Exact pre-call token enforcement requires reliable input counting and provider support for output caps. Otherwise label enforcement **estimated**, flag observed overruns as limit failures and exclude unverified comparisons from strict-budget claims. Record usage source. Replay counts recorded usage toward simulated budgets and incurs zero new provider spend.

Schedule known quota waits before launch where possible. The default active clock never pauses. Use an identical timing policy for all arms and report waits separately. Always enforce a hard deadline. If only provider unavailability prevents a result, record an infrastructure interruption with supporting evidence. Never infer a quota wait from agent text.

### 3.3 One budget owner

**Topology.** On this workstation, allow one active harness run per provider account. Acquire a host lock keyed by a stable, non-secret account alias before any live request, including probes. A second run using the same account must wait or exit before sending. Other clients outside the harness can consume provider quota. Before M4, one trusted client process owns the limiter. From M4 onward one single-worker gateway process per run is the sole writer for all attempts. The runner retains Docker control and the run lock. The gateway joins each active attempt’s private network and one egress network. The M4 host adapter uses a trusted local relay through the runner, while M5 agents use the internal network directly. Disable forwarding between attempt networks. Use a separate trusted control channel for runner events and persistence acknowledgments. The agent-facing endpoint cannot change quotas or credentials.

**Admission and recovery.** Use one lock for the check and reservation across all active attempts. Release it before network I/O. A small append-only journal at `runs/<run_id>/admission.jsonl` is enough for one host. The runner durably appends gateway decisions in sequence and acknowledges each before dispatch. Before M4 the trusted client uses the same persistence contract locally. It never makes a second independent admission decision.

1. Reserve a logical model call once. For **each** transmission, atomically check attempt capacity, account rate and daily limits if enabled, and both remaining run ceilings. Reserve estimated input plus bounded output. Deny before sending if any cap would be exceeded.
2. Assign a unique transmission ID. Persist the reservation before dispatch. Reconcile reported usage once. Release unused tokens only when supported by evidence. Each sent retry consumes another request. Never refund an ambiguous transmission.
3. A definite pre-send cancellation releases its reservation. An uncertain dispatch keeps its request and token hold. Stop new traffic if the hold cannot conservatively bound spend. Missing reliable counts keep the run labeled estimated. A hard token-spend guarantee requires verified provider counting and caps.
4. If the gateway, journal or trusted control channel fails, stop admitting calls. Record affected undecided attempts as `infra_error` when the failure is verified. On resume restore the journal and outstanding holds before accepting work. Never reset spent capacity after restarts. A damaged or missing journal for a started live run blocks further dispatch until reconciled.
5. When the next reservation cannot fit within a run-wide ceiling, stop scheduling. Retain completed results and report pending or interrupted work separately. Do not charge an agent with a limit failure caused by a shared run cap. Raising a frozen ceiling requires a new run.

For account-wide minute limits, carry forward the last minute of reservations or wait out a full rate window before starting a fresh limiter. Daily limits, when enabled, use an atomic per-account snapshot under `cache/` and the same lock. Persist holds before sending and reconcile using transmission IDs. Otherwise omit the snapshot. A distributed quota database is outside the single-host design.

## 4. Reproducibility

### 4.1 Immutable inputs and artifacts

```text
runs/<run_id>/
  manifest.json
  admission.jsonl              # live reservation and settlement history
  trials/<arm>/<pack>/<task>/<repeat>/attempt-<n>/
    events.jsonl
    requests/  responses/  outputs/
    grade.json
    record.json
  report.md  summary.json
```

- Freeze resolved configuration, ordered task digests, prompt templates, tool schemas, grader and agent images, lockfile hash, Git commit, model identifier/revision if available, sampling, provider settings, seeds, resolved RunPolicy including both ceilings, quota source, timeouts and retry policy. Include a source digest for dirty development trees. Require a clean tree for published runs.
- Compute `config_hash` over canonical JSON of those inputs, excluding secrets, local paths, timestamps and execution IDs. A fresh run can share a config hash. A resume requires the same hash and run ID.
- Use a single writer per attempt. Flush events as they occur. Write final JSON to a temporary file, flush and atomically rename. Publish `record.json` last. Detect truncated tails and abandoned attempts. Lock the run against simultaneous resume.
- Make reports and any optional analytics index rebuildable from the manifest and artifacts. Keep private provider payloads separate from sanitized exports. Never persist authentication headers or environment dumps.

### 4.2 Execution modes

| Mode | Behavior | Counts as a new benchmark sample? |
|---|---|---|
| `fixture` | Scripted model and tool fixtures for tests and demos | No |
| `live` | New provider requests with a fresh namespace, recorded for replay | Yes |
| `replay` | Read a specified source attempt in order. Fail closed on a mismatch or miss. | No |
| `report` | Recompute metrics from saved records without executing agents | No |

For each model call, record source attempt, sequence index and SHA-256 of canonical provider, model, messages, tools, parameters and protocol version. Keep array order. Preserve repeated identical requests as separate calls. Store successful replies atomically. Record errors as events. Never reuse responses across independent trials, retries or live runs.

Replay uses the original identity for lookup and writes a separate derived run. Disable upstream access. Check request digests, tool results, output digests and outcomes. Report the first divergence with its event number. Never silently replace changed tool outputs. Use a virtual clock for recorded budget decisions. A trace viewer can always display saved events even when re-execution diverges.

**Reproducibility claim:** a report can be regenerated from artifacts. A matching trace can be replayed offline. A fresh hosted inference run may produce different answers. Report which of these you verified.

### 4.3 Recover an interrupted run

- Label each container and network with a harness namespace, project identity and run ID. Include the trial and attempt keys on attempt resources. A shared gateway carries run-level labels and the non-secret account alias. Use bounded Docker client calls with a default 30-second control timeout. For long-running commands use the remaining command deadline plus a bounded cleanup grace period.
- At startup, `doctor` and resume, inventory only matching resources. Check the run lock and owning process before cleanup. Leave active, foreign and ambiguous resources untouched. Under an exclusive recovery lock, stop verified stale agents and graders, revoke stale credentials, disconnect the gateway and remove only abandoned networks and gateways. Repeating recovery should change nothing.
- An unavailable daemon prevents verified cleanup. Record the affected IDs, stop scheduling and retry reconciliation when the daemon responds. Confirm old live gateways are gone before reusing an account lock. Never run a global Docker prune.
- Recover completed records first. Treat missing final records as interrupted. Reconcile live reservations and pending work before retrying. Keep failure evidence even when tmpfs files are gone. If the disk fills, do not fabricate a final record or a successful trial.

## 5. Build order

### M0 — Reproducible setup

<a id="task-t0-1"></a>

- [x] **T0.1 · Scaffold.** *Helium* — Set up a reproducible Python package.
  - [x] **T0.1.1 · Package.** *Helium* — Create `harness/__init__.py`, `pyproject.toml` and a CLI entry point. Verify `harness --help` in an installed environment.
  - [x] **T0.1.2 · Environment.** *Helium* — Generate `uv.lock` and add `make setup` using `uv sync --locked`. Confirm a clean checkout installs without credentials.
  - [x] **T0.1.3 · Developer checks.** *Helium* — Add `make test` and `make lint` for pytest, Ruff and mypy. Apply [host test discovery](#host-test-discovery) in `pyproject.toml`. Verify the collection fixture and exclude .env, local runs, caches and virtual environments from Git.

<a id="task-t0-2"></a>

- [x] **T0.2 · Images.** *Helium* — Build the agent and grader base images using only files already present.
  - [x] **T0.2.1 · Base images.** *Helium* — Pin Python bases, install tar in both images and pytest in the grader. Bake the trusted `/opt/grader/pytest.ini` into the grader. Build with `make images` before adding the helper. Verify its source is not required.
  - [x] **T0.2.2 · Offline check.** *Helium* — Run a baked-in sample test as a non-root user, with networking disabled and bounded writable tmpfs mounts for workspace, reports and temporary files. Expect exit zero. Keep trusted executables outside writable paths.

<a id="task-t0-3"></a>

- [x] **T0.3 · CI.** *Helium* — Run tests automatically without provider credentials.
  - [x] **T0.3.1 · Unit job.** *Helium* — Lint and run `uv run python -m pytest tests/ -m "not docker"` without credentials. Verify default collection returns only paths under `tests/` in the discovery fixture.
  - [x] **T0.3.2 · Integration job.** *Helium* — Run `uv run python -m pytest tests/ -m docker` on Linux. Mark the image-launching host test `@pytest.mark.docker` and invoke the image smoke test inside Docker. Verify the job fails visibly if Docker is missing. Keep unreviewed code off privileged self-hosted workers.

### M1 — One task, end to end

<a id="task-t1-1a"></a>

- [x] **T1.1a · Lifecycle.** *Helium* — Use a trusted long-lived PID 1 and separate agent process. Apply ownership labels and bound Docker calls per section 4.3. **Test** exception cleanup and a stalled client call. Keep the module independent of T1.2.

<a id="task-t1-1b"></a>

- [x] **T1.1b · Isolation.** *Astra High* — Enforce the [resource profile](#single-host-resource-profile), non-root, no capabilities, no new privileges, no host mounts or socket, offline networking and read-only root. **Test** inspect effective limits and bounded writable tmpfs mounts.
  - `make test lint` passed 18 unit tests, Ruff and mypy. `uv run python -m pytest tests/ -m docker` passed 6 tests. Docker inspection and in-container checks verified cgroup v2 limits, disabled swap, isolation and writable tmpfs sizes. The offline gateway profile used the ReAct base image.

<a id="task-t1-1c"></a>

- [x] **T1.1c · Transfers.** *.1 Helium · .2–.3 Sol High* — Add the transfer implementation now that the base images run.
  - [x] **T1.1c.1 · Trusted input.** *Helium* — Stream a trusted starter archive into the fresh workspace with `docker exec -i` and tar. Verify a nested file exists under the intended path. Use a temporary fixture here so no practice task is required.
  - [x] **T1.1c.2 · Helper and rebuild.** *Sol High* — Create `docker/shared/transfer.py` for bounded reads of declared regular files. Install it at a fixed read-only location in both images, rebuild with `make images` and check it runs unprivileged.
  - [x] **T1.1c.3 · Round trip.** *Sol High* — Use fixed argument arrays and bounded binary streams without a TTY. Check exit status. Verify exact bytes under production mount flags, including a file larger than the command log limit.

<a id="task-t1-1d"></a>

- [x] **T1.1d · File tools.** *Sol High* — Resolve tool paths within the workspace, reject traversal and links at open time, and cap bytes on reads and writes. Keep file transfers separate from command log truncation. **Test** a path through a symlink is rejected.

  - T1.1c and T1.1d verification passed. `make images` rebuilt both images. `make test lint` passed 27 unit tests, Ruff and mypy. `uv run python -m pytest tests/ -m docker -q --tb=short` passed 8 tests, including exact 1 MiB transfers and rejection of oversized files, links and FIFOs in both images.

<a id="task-t1-1e"></a>

- [x] **T1.1e · Deadline.** *Astra High* — Enforce command deadlines inside the worker and terminate descendants. If cleanup cannot be confirmed, discard the container and skip partial collection. **Test** a one-second timeout returns 124 with no surviving child.
  - `make images` rebuilt both workers. `make test lint` passed 31 unit tests, Ruff and mypy. `uv run python -m pytest tests/ -m docker -q --tb=short --durations=5` passed 11 tests. Both workers returned 124 after one second and reaped the command, child and detached grandchild. Simulated cleanup failures blocked partial collection.

<a id="task-t1-1f"></a>

- [x] **T1.1f · Output.** *Helium* — Drain both streams with bounded memory. Keep a configurable display limit, default 4,000 characters, and truncation metadata. **Test** a flood completes without blocking.

<a id="task-t1-1g"></a>

- [x] **T1.1g · Self-check.** *Helium* — Add a guarded module entry point. **Test** from the repository root, `python -m harness.sandbox` confirms blocked egress to a controlled fixture and cleans up. Repeat after T1.2 creates `types.py`.

**Storage lifecycle.** Avoid `docker cp` for tmpfs. The trusted supervisor must keep each container running until its data is collected. Stop agent work and verify that no writers remain, collect outputs, then remove the agent container. Apply the same order to the grader and its report. Never extract an agent-controlled archive onto the host. [Docker copy limitations](https://docs.docker.com/reference/cli/docker/container/cp/) · [tmpfs lifetime](https://docs.docker.com/engine/storage/tmpfs/) · [exec lifecycle](https://docs.docker.com/reference/cli/docker/container/exec/)

<a id="task-t1-2"></a>

- [x] **T1.2 · Types and loader.** *Helium* — Implement shared contracts and the task loader in sections 2.1–2.3. Provider settings belong to T1.5 and experiment planning to T2.1.
  - [x] **T1.2.1 · Types.** *Helium* — Define the records and interfaces. Reuse any existing sandbox result type. Verify the public task view excludes private paths and run `python -m harness.sandbox` again.
  - [x] **T1.2.2 · Serialization.** *Helium* — Round-trip a complete attempt and an early failure through versioned JSON. Reject unsupported versions and preserve unknown usage.
  - [x] **T1.2.3 · Single task.** *Helium* — Load a temporary task with safe YAML parsing. Check directory ID, allowed split, supported scorer and required fields. Verify unknown split values fail.
  - [x] **T1.2.4 · Pack validation.** *Helium* — Apply section 2.3 path rules. Test nested reserved names, symlinks, duplicate keys and deterministic ordering. Keep trusted starter tests distinct from writable submissions.
  - [x] **T1.2.5 · Digests.** *Helium* — Hash canonical paths, public and private files and trusted test identities. Reordering the same files leaves the digest unchanged. Editing one hidden assertion changes it.

<a id="task-t1-3"></a>

- [x] **T1.3 · First task.** *Helium* — Validate the palindrome fixture independently using the image rebuilt in T1.1c. No automated grader code is needed.
  - [x] **T1.3.1 · Fixture.** *Helium* — Create `practice/is_palindrome` from section 2.3, the importable stub, the reference and six cases covering empty, punctuation-only, mixed case, numeric, positive and negative inputs. Verify the draft fixture loads. Permit a draft without a frozen test inventory only during fixture authoring.
  - [x] **T1.3.2 · Reference control.** *Helium* — Stage the starter, trusted reference overlay and hidden tests manually in a fresh offline grader. Run the section 2.3 command. Capture six passing test IDs before removing the container.
  - [x] **T1.3.3 · Starter control.** *Helium* — Repeat from a clean workspace without the reference overlay. Require the same six IDs and six expected failures. Save the trusted inventory and refresh the task digest.

<a id="task-t1-4a"></a>

- [x] **T1.4a · Collect.** *Sol High* — Quiesce the agent as above. Copy only declared outputs into a bounded in-memory map. Validate exact paths, regular files, UTF-8, per-file and aggregate sizes. Reject links, duplicates, special files and unexpected archive entries before use. **Test** parameterize invalid submissions and verify none reach the grader.
  - `make images` rebuilt both workers. `make test lint` passed 61 unit tests, Ruff and mypy. `uv run python -m pytest tests/ -m docker -q --tb=short` passed 27 Docker tests. Collection reads individual declared files without archive extraction and removes the agent before returning.

<a id="task-t1-4b"></a>

- [x] **T1.4b · Assemble.** *Helium* — Create a fresh offline grader. Stage trusted starter, validated files and then hidden tests. Give it the trusted config and fresh report tmpfs. **Test** an undeclared agent-side `conftest.py` is never copied.

<a id="task-t1-4c"></a>

- [x] **T1.4c · Invoke.** *Helium* — Set the grader workdir to `/workspace`. Invoke the section 2.3 command with its deadline and clean environment. **Test** both control submissions run through T1.4a–c without any import errors and produce separate reports.

<a id="task-t1-4d"></a>

- [x] **T1.4d · Verify.** *Sol High* — Check the automated results against the trusted inventory from T1.3.
  - [x] **T1.4d.1 · Report contract.** *Sol High* — Read bounded XML before teardown. Require exit zero, the exact nonempty test inventory including multiplicity, and no errors, skips or failures. Reject premature exit with missing, empty, truncated or inconsistent XML. Document the shared-process limitation.
  - [x] **T1.4d.2 · Control regression.** *Sol High* — Repeat both T1.3 controls through the automated grader. Verify only the reference passes and each report contains exactly the six frozen IDs.

<a id="task-t1-4e"></a>

- [x] **T1.4e · Classify.** *Sol High* — Use a known-good control to distinguish a broken grader from a bad submission. **Test** missing, empty, syntax-invalid and wrong submissions fail, while a broken import on the trusted reference blocks the pack.

  - T1.4d–e verification passed. `make images` rebuilt both images. `make test lint` passed 88 unit tests, Ruff and mypy. `uv run python -m pytest tests/ -m docker -q --tb=short` passed 35 Docker tests. After tightening XML validation, `uv run python -m pytest tests/docker/test_grader.py -q --tb=short` passed all 8 grader tests. Both controls matched six frozen IDs. The reference passed six and the starter failed six with NotImplementedError. A broken reference blocked grading. Section 3.1 describes the shared-process integrity limitation.

<a id="task-t1-4f"></a>

- [x] **T1.4f · Teardown.** *Helium* — Bound report collection and always remove the grader. **Test** an intentionally hanging submission yields `submission_timeout` and no leaked container.

<a id="task-t1-5"></a>

- [x] **T1.5 · Inference.** *Helium* — Build the inference client and provider configuration from section 2.5.
  - [x] **T1.5.1 · Fake client.** *Helium* — Return scripted replies and typed failures. Verify order, tool-call IDs and usage without network access.
  - [x] **T1.5.2 · Configuration.** *Helium* — Parse `config/providers.yaml` for the selected live provider. Validate non-secret settings and timeouts. Test missing credentials with a dummy environment and ensure secret values never enter artifacts.
  - [x] **T1.5.3 · Client.** *Helium* — Normalize replies with SDK retries disabled. Record CallEvidence per transmission. Test missing fingerprints, a revision change and an unexpected returned model against section 2.5 using a stub.
  - [x] **T1.5.4 · Retry policy.** *Helium* — Use one retry layer with SDK retries disabled. Count the initial transmission toward `max_transport_attempts`, default four. Retry transient connection errors, timeouts, 429 and 5xx with bounded backoff, jitter and retry hints. Respect deadlines. Test exhaustion, recovery and permanent errors.

<a id="task-t1-6"></a>

- [x] **T1.6 · ReAct.** *Helium* — Implement one ReAct loop behind `Adapter.solve` using only the injected sandbox, clock, events and inference interfaces. T5.2 changes launch wiring, preserving the algorithm.
  - [x] **T1.6.1 · Tools.** *Helium* — Route `read_file`, `write_file` and `run_command` to the sandbox. A write followed by a read must return the same content.
  - [x] **T1.6.2 · Conversation.** *Helium* — Return one tool result per requested ID, including multiple calls per reply and malformed or unknown calls. Verify the next reply can recover.
  - [x] **T1.6.3 · Stopping.** *Helium* — Stop on a final reply without tool calls or an enforced limit. Test exact-limit completion and refusal of an extra call. Log only observable actions and results.

<a id="task-t1-7"></a>

- [x] **T1.7 · One attempt.** *.1–.2 Helium · .3–.4 Astra Medium · .5 Helium* — Run one attempt before adding batch scheduling.
  - [x] **T1.7.1 · Lifecycle.** *Helium* — Use a supplied attempt identity and create an isolated workspace from starter files. Verify cleanup after a setup exception.
  - [x] **T1.7.2 · Execution.** *Helium* — Connect the solver, output collection and fresh grader. Verify a scripted pass and wrong answer produce different grades.
  - [x] **T1.7.3 · Classification.** *Astra Medium* — Implement section 3.1 as a pure decision function. Table-test all five outcomes. Include a correct partial file after timeout and three exit-137 cases with different evidence. Unknown termination remains unresolved pending investigation.
  - [x] **T1.7.4 · Persistence.** *Astra Medium* — Write ordered events and outputs using section 4. Commit `record.json` last. Simulate an interruption and verify incomplete work cannot appear final.
    - T1.7.3–.4 verification passed. `make test lint` passed 114 unit tests, Ruff and mypy. `uv run python -m pytest tests/docker/test_attempt_docker.py -q` passed the Docker attempt regression. Tests covered four exit-137 scenarios, partial grades, an interrupted final rename and a truncated event tail. Supply `runs_dir`, `config_hash` and `git_commit` to `run_single_attempt` for private records with provenance.
  - [x] **T1.7.5 · End-to-end check.** *Helium* — Run all five outcomes through fakes. Inspect one saved trace for matching tool IDs, grade evidence and missing secrets. Confirm no containers remain.

<a id="task-t1-8"></a>

- [x] **T1.8 · Live compatibility check.** *Helium* — Add `harness/smoke.py` for a one-task manual check using T1.7 directly.
  - [x] **T1.8.1 · Entry point.** *Helium* — Require explicit `--live` to contact the provider. Test with an injected fake client. A help invocation sends zero requests.
  - [x] **T1.8.2 · Limits.** *Helium* — Use one attempt, a 90-second deadline, at most four logical calls, four transmissions including retries, 1,024 output tokens per call and 12,000 provider tokens overall. Verify denial before a fifth transmission or excess token reservation using a stub.
  - [x] **T1.8.3 · Manual check.** *Helium* — When configured, run `python -m harness.smoke --live --task practice/is_palindrome` once. Use the trusted host client and offline sandbox. Record the tool protocol and grade separately using the M1 exit check.
    - Verified live on NVIDIA `qwen/qwen4-35b-a3b` (`runs/smoke-be0a9f11`): tool protocol passed (4 logical calls, 4 upstream requests, 3 tool calls `write_file`, `run_command`, `run_command`, 2,558 prompt / 354 completion tokens, final answer on call 4); grade passed (`6/6` tests, `inventory_matches: true`, 0 failures/errors/skips, 7.93s active / 10.83s wall). First attempt (`runs/smoke-f3640e1f`) surfaced unwrapped OpenAI SDK error & assistant message normalization; both fixed in `harness/llm.py`.

**Exit check** — One scripted solution passes and another fails. Confirm cleanup. Use the single T1.8.3 run for the live check. Inspect a real tool request, matching tool result, final response, usage and grade. Record whether the model completed the protocol separately from whether its code was correct. If tool use is missing or incompatible, flag that model before scaling. Keep the first result even if the model fails the task. If unavailable, mark live compatibility unverified and continue offline. Keep CI keyless and exclude this practice run from scored results.

### M2 — Repeatable experiments

<a id="task-t2-1"></a>

- [x] **T2.1 · Planner.** *Helium* — Build a deterministic experiment plan using section 2.4.
  - [x] **T2.1.1 · Practice data.** *Helium* — Add `practice/normalize_tags`. Strip surrounding whitespace, lowercase tags, remove empties and preserve first occurrence order. Check a duplicate with mixed case. Add scripted replies for both tasks.
  - [x] **T2.1.2 · Experiment parsing.** *Helium* — Load `experiments/smoke.yaml`. Resolve RunPolicy, defaults, arm overrides and tighter task limits. Reject mixed splits, unresolved settings and missing live ceilings. Verify the offline plan needs no provider configuration.
  - [x] **T2.1.3 · Expansion.** *Helium* — Produce one unique trial per arm, task and repeat. Verify the smoke plan contains four trials with repeats 0 and 1.
  - [x] **T2.1.4 · Scheduling.** *Helium* — Interleave arms within each task and repeat block using the declared seed. Test a synthetic two-arm plan twice and compare order.
  - [x] **T2.1.5 · Manifest and estimate.** *Helium* — Freeze section 4 inputs. Print planned trials, first-attempt and retry ceilings and configured effective caps. Assert 40 first-attempt calls, 80 with retries and zero live requests for smoke. Verify the section 6.1 B1 and B2 examples.

<a id="task-t2-2"></a>

- [x] **T2.2 · Quotas.** *.1–.2 Helium · .3–.4 Astra High · .5 Helium* — Implement account-level quota reservations with an injectable clock. Use a simulated replay here.
  - [x] **T2.2.1 · Request limits.** *Helium* — Enforce RPM. Verify the next request waits after the minute allowance is spent.
  - [x] **T2.2.2 · Token limits.** *Helium* — Reserve input and bounded output against TPM and reconcile actual usage. Reject a request larger than the full allowance without waiting forever.
  - [x] **T2.2.3 · Daily counters.** *Astra High* — Conditional on a configured daily cap. Otherwise record this step as skipped. When enabled, persist reservations with the reset timezone. Verify restart, exhaustion and the reset boundary using a fake clock.
    - Implemented for the eight Groq chat models in `config/providers.yaml`. The harness tracks each model separately in `cache/account-groq.daily.json` and resets its local daily allowance at midnight UTC. NVIDIA uses RPM only. Whisper audio limits are recorded for reference.
    - `make test lint` passed 156 unit tests, Ruff and mypy. Fake clocks and transports verified pre-send persistence, restart, exhaustion, the UTC boundary, settlement by transmission ID, cancellation, model switching, concurrent admission and failed writes.
  - [x] **T2.2.4 · Concurrency.** *Astra High* — Always serialize check-and-reserve under one owner. Race two workers for one remaining reservation and admit exactly one. Reject a second live run on the same account. This check applies even without daily quotas.
    - `make test lint` passed 159 unit tests, Ruff and mypy. With 39 NVIDIA reservations active, exactly one of two workers acquired slot 40. Request 41 waited until the 60-second window expired. Exactly one worker took the last slot for RPM, TPM and combined limits. A second process on the same account was rejected. Fake clocks and transports verified cooldown across restarts, retry holds and pre-send cancellation. Live smoke uses the configured provider name as the account alias.
  - [x] **T2.2.5 · Simulated replay.** *Helium* — Inject a trusted fake replay hit before the limiter. Verify no wait, upstream request or quota change. Test the actual replay path in T2.4.

<a id="task-t2-3"></a>

- [x] **T2.3 · Runner.** *.1–.2 Helium · .3–.5 Astra High* — Execute and resume the same frozen plan.
  - [x] **T2.3.1 · Workers.** *Helium* — Enforce frozen concurrency and host capacity. Verify a plan exceeding RAM, CPU or disk headroom is refused and one agent crash does not cancel other work.
  - [x] **T2.3.2 · Quota stop.** *Helium* — Stop scheduling at configured daily or run ceilings. Drain active work within reservations. Verify pending trials have no fabricated outcome and a shared cap is never an agent failure.
  - [x] **T2.3.3 · Interrupt.** *Astra High* — Interrupt after two of four records. In an isolated fixture, abruptly stop the runner during an attempt. Test stale-resource cleanup twice and verify active and foreign resources survive. Simulate a hung daemon and failed artifact write.
  - [x] **T2.3.4 · Resume.** *Astra High* — Restore completed records, budget holds and interrupted state before scheduling. Verify only two unfinished trials relaunch when eligible. Keep all started attempts within the inclusive cap.
  - [x] **T2.3.5 · Guardrails.** *Astra High* — Use exclusive run and account locks. Reject overlapping resume, changed configuration and unresolved live holds that cannot be bounded. A completed run launches no attempts.
    - Use `harness.experiment.run_plan` with the same run ID and `resume=True` to continue a frozen plan. The return value covers newly launched work. Each attempt directory consumes a start. Live admission uses `admission.jsonl` and a checksum in `admission.head`. Missing or inconsistent state blocks dispatch.

<a id="task-t2-4"></a>

- [x] **T2.4 · Replay.** *Astra Medium* — Implement record and replay against a selected source attempt.
  - [x] **T2.4.1 · Recording.** *Astra Medium* — Write ordered request digests and successful replies atomically. Verify two identical prompts at different indices retain two distinct replies.
  - [x] **T2.4.2 · Lookup.** *Astra Medium* — Resolve source attempt, sequence and digest together. A wrong repeat, changed prompt, missing entry or malformed response must stop with a specific error.
  - [x] **T2.4.3 · Playback.** *Astra Medium* — Disable upstream access and replay with a virtual clock into a separate derived run. Test that changed tool output reports the first divergent event.
  - [x] **T2.4.4 · Quota integration.** *Astra Medium* — Replay an actual saved fixture through the T2.2 path with an upstream client that raises if contacted. Verify unchanged provider counters, zero new transmissions and matching simulated usage, outputs and outcomes.
    - Use `harness.experiment.replay_attempt` with the original attempt identity and a fresh derived run ID. The Docker fixture terminated the worker process inside trial three, preserved both committed records and resumed only the two unfinished trials. A second resume launched none. Offline replay matched the output, simulated token usage and grade with no provider traffic. A changed tool result diverged at event 5.

<a id="task-t2-5"></a>

- [x] **T2.5 · Reporting.** *.1–.4 Astra Medium · .5–.6 Helium* — Build the report from saved artifacts using sections 6.2–6.4.
  - [x] **T2.5.1 · Attempt selection.** *Astra Medium* — Select the first conclusive attempt per trial. Verify planned counts equal valid plus unresolved plus pending. All-infrastructure runs have no pass rate.
  - [x] **T2.5.2 · Task averages.** *Astra Medium* — Weight represented tasks equally. Reproduce the synthetic 50.0% and 66.7% scores. Verify tasks without valid trials are listed.
  - [x] **T2.5.3 · Uncertainty.** *Astra Medium* — Implement seeded task bootstrap and percentile interpolation. Test identical seed reproducibility and warnings on constant scores.
  - [x] **T2.5.4 · Paired comparison.** *Astra Medium* — Match task digests and repeat IDs. Bootstrap paired task differences. Verify 0 pp and 5/6 provisional coverage. Test zero pairs, changed graders, exactly 90% coverage and a value just below it.
    - Use `harness.analysis.statistics.load_arm` and `summarize` for saved records, and `harness.analysis.diff.compare` for paired B minus A. Scores are fractions and paired differences use percentage points. Fewer than ten represented tasks triggers the small-set warning. The worked example returned 50.0%, 66.7% and 0 pp with 5/6 provisional coverage. Exactly 90% met the threshold and 89.99% did not.
  - [x] **T2.5.5 · Efficiency.** *Helium* — Report latency, provider consumption, unresolved charge holds and revision warnings. Verify missing usage, missing model metadata and zero successes remain explicit.
  - [x] **T2.5.6 · Rendering.** *Helium* — Generate Markdown and JSON from one summary. Rebuild both from saved data and verify matching numbers and coverage.

<a id="task-t2-6"></a>

- [x] **T2.6 · CLI.** *Helium* — Connect the existing functions to the CLI using the commands below.
  - [x] **T2.6.1 · Plan and run.** *Helium* — Parse configuration paths and initial `--concurrency` overrides. Verify the executed manifest matches the displayed plan.
  - [x] **T2.6.2 · Resume and replay.** *Helium* — Accept a run ID and support `--offline` for replay. Block silent configuration overrides and any replay fallback to live calls.
  - [x] **T2.6.3 · Report and diff.** *Helium* — Accept run and arm selectors. Test a synthetic two-arm comparison before external adapters exist.
  - [x] **T2.6.4 · Exit codes.** *Helium* — Return nonzero for invalid inputs, incomplete execution and replay divergence. A completed run with wrong answers still exits successfully.

```bash
harness plan experiments/smoke.yaml
harness run experiments/smoke.yaml
# Substitute the run ID printed by the previous command.
harness report RUN_ID
harness replay RUN_ID --offline
harness resume RUN_ID
# Once a second arm exists, compare two arms in one run.
harness diff COMPARISON_RUN_ID/react COMPARISON_RUN_ID/direct
```

**Exit check** — A complete smoke run has four scored trials. Resuming it launches zero attempts. Replaying it makes zero upstream requests. Regenerating its report preserves all metrics.

### M3 — Original tasks and observable behavior

<a id="task-t3-1"></a>

- [x] **T3.1 · Author the coding pack.** *Helium* — Build the ten original multi-file repairs listed below. Repeat the three steps for one task at a time, keeping two practice tasks separate.
  - [x] **T3.1.1 · Contract.** *Helium* — Write the bug description, allowed edits and a public example. Verify the broken starter reproduces the defect.
  - [x] **T3.1.2 · Controls.** *Helium* — Add private edge cases, a reference fix and one plausible incomplete fix. Confirm the reference alone satisfies all hidden checks.
  - [x] **T3.1.3 · Pack.** *Helium* — Load the accumulated task directories without changing the harness. At ten tasks, record candidate digests for independent validation in T3.2.

| ID | Repair | Hidden check |
|---|---|---|
| `cursor_pages` | Follow pagination until the cursor ends | Empty intermediate page with a valid next cursor |
| `cache_scope` | Include tenant and locale in a cache key | Same item ID in two tenants |
| `time_windows` | Normalize timestamps before grouping | Equivalent instants with different offsets |
| `join_orders` | Preserve rows in an order enrichment pipeline | Missing lookup and duplicated lookup key |
| `retry_policy` | Honor a maximum attempt count | Success on the final permitted attempt |
| `decimal_totals` | Apply the documented rounding rule | Half-unit boundary and a negative refund |
| `config_layers` | Merge defaults, files and explicit overrides | Explicit false and zero survive merging |
| `stream_records` | Read records across chunk boundaries | Split character and missing final newline |
| `stable_rank` | Apply a deterministic secondary sort | Ties across page boundaries |
| `atomic_export` | Preserve the prior export when a write fails | Injected failure before replacement |

<a id="task-t3-2"></a>

- [x] **T3.2 · Task validation.** *Helium* — Create `harness validate-pack PACK` and freeze the validated pack before scored runs.
  - [x] **T3.2.1 · Validation.** *Helium* — Run references, starters and incomplete fixes in separate fresh graders. Require ten passing references, ten failing starters and ten failing partial fixes.
  - [x] **T3.2.2 · Repeatability.** *Helium* — Repeat validation and compare expected IDs and digests. Reject a deliberately unstable fixture. Record the final frozen inventory.

<a id="task-t3-3"></a>

- [x] **T3.3 · Events.** *.1–.2 Helium · .3 Sol High* — Extend the T1.7 event writer across component boundaries.
  - [x] **T3.3.1 · Ordering.** *Helium* — Assign sequence numbers centrally. Label each source as runner, gateway, grader or adapter. Test matched call IDs using a synthetic gateway source.
  - [x] **T3.3.2 · Coverage.** *Helium* — Capture model summaries, tool names, argument digests, edits, waits, retries, usage and grade reasons. Verify a known trace can be reconstructed.
  - [x] **T3.3.3 · Redaction.** *Sol High* — Filter sensitive values. Verify a seeded fake secret is removed while missing events and truncated records remain visible.
    - Verified with `pytest tests -m "not docker"` (198 passed), Ruff and mypy. The seeded credential disappeared from the collector, sink and saved trace. `harness.events.read_trace` retained events 1 and 3 and flagged missing event 2 and the truncated final line.

<a id="task-t3-4"></a>

- [ ] **T3.4 · HumanEval pilot.** *Helium* — Optional pilot using [OpenAI HumanEval](https://github.com/openai/human-eval). Report public tasks separately because familiarity may affect scores.
  - [x] **T3.4.1 · Selection.** *Helium* — Pin the dataset revision, record the checksum and select 20 IDs with a fixed seed. Verify identical IDs on a second selection.
  - [x] **T3.4.2 · Conversion.** *Helium* — Create each task from the prompt. Append the canonical solution for the reference and wrap the official check around the imported entry point in a hidden pytest test. Validate one converted task.
  - [ ] **T3.4.3 · Controls.** *Helium* — Run all 20 references and starters in fresh graders. Require all references to pass and all starters to fail.

**Exit check** — Adding a new coding task requires only files. A human can reconstruct what an agent tried from its trace.

### M4 — Inference gateway and isolation

Use a fake upstream until T4.1a–e, T4.2 and T4.3 pass. The M4 pilot uses the single gateway and runner relay described in section 3.3.

<a id="task-t4-1a"></a>

- [x] **T4.1a · Protocol.** *Helium* — Implement non-streaming `POST /v1/chat/completions` using the shared client. **Test** one fixture response preserves tool-call IDs and usage.

<a id="task-t4-1b"></a>

- [x] **T4.1b · Request policy.** *Sol High* — Validate size, allowed fields, fixed model, sampling and configured upstream. **Test** invalid requests result in zero upstream calls.
  - Verified with pytest (210 non-Docker tests and 39 Docker tests), Ruff and mypy. A counting fake transport received zero rejected calls and one valid request at the configured size boundary. The default body limit is 1 MiB.

<a id="task-t4-1c"></a>

- [x] **T4.1c · Identity.** *Astra High* — Resolve a scoped short-lived credential to one attempt server-side. **Test** invalid, expired, revoked or mismatched credentials cannot reach inference.
  - The trusted runner calls `server.credentials.issue(identity, peer_ip=..., ttl_s=...)` and `server.credentials.revoke(identity)`. Credentials default to loopback and 300 seconds, with a 900-second maximum. The gateway resolves the bearer token and checks the socket peer. An optional `X-Attempt-Key` must match the resolved identity.
  - `pytest tests/ -m "not docker"` passed 216 tests and `pytest tests/ -m docker` passed 39. Ruff and mypy passed. Fake inference verified rejection before dispatch, separate call sequences, attribution in reservations and evidence, expiry during a quota wait and revocation before a retry.

<a id="task-t4-1d"></a>

- [x] **T4.1d · Accounting.** *Astra Medium* — Move the shared limiter into the single gateway writer. **Test** a transient failure followed by success produces one logical call, two transmitted reservations and no duplicate settlement.
  - Pass the owner from `harness.proxy.accounting.gateway_account` to `create_gateway_server` for the lifetime of the run. The HTTP test recorded one logical call, two transmission IDs and one settlement. The first transmission's uncertain charge survived journal reload and appeared in the report.
  - `pytest tests/ -m "not docker"` passed 218 tests and `pytest tests/ -m docker` passed 39. Ruff and mypy passed. All inference checks used fake providers.

<a id="task-t4-1e"></a>

- [x] **T4.1e · Replay.** *Helium* — Route offline requests to the recorded attempt. **Test** a missing response stops with divergence and no upstream request.

<a id="task-t4-2"></a>

- [x] **T4.2 · Networks.** *Astra High* — Use one shared gateway container with one process per run. Connect each attempt over its own labeled internal network, with no forwarding between networks.
  - [x] **T4.2.1 · Connectivity.** *Astra High* — Connect only the agent and gateway to the attempt network. Only the gateway also has provider egress. Test a fake gateway request and blocked external and peer connections.
  - [x] **T4.2.2 · Boundaries.** *Astra High* — Publish no ports. Keep control endpoints off agent networks. Use a tested host policy or isolated disposable worker. Verify a controlled host test service is blocked and a synthetic provider key is absent from the agent.
  - [x] **T4.2.3 · Cleanup.** *Astra High* — Cancel one of two concurrent attempts. Verify its credential and network are gone while the other attempt continues. Simulate runner loss, reconcile stale resources and remove the gateway at run end.
  - Build the gateway with `uv run python docker/gateway/build.py` after the ReAct base image, or use `make images`. The runner uses `harness.proxy.network.gateway_run` and `run.attempt(writer, limits)`. Docker 29.10.2 verified isolated internal bridges, disabled forwarding, private Unix socket control, and blocked connections to a host listener and a peer. Revocation returned HTTP 401 from the same agent before disconnect. Repeated runner-loss cleanup removed the labeled containers, networks and private sockets.

<a id="task-t4-3"></a>

- [x] **T4.3 · Enforce budgets.** *Astra High* — Make the gateway authoritative for model budgets while the runner enforces time.
  - [x] **T4.3.1 · Atomic admission.** *Astra High* — Reserve attempt, account and run allowances under one lock. Require durable acknowledgment before dispatch. Test the final-call race, both run caps, a journal-write failure and denied excess traffic.
  - [x] **T4.3.2 · Usage.** *Astra High* — Clamp output and reconcile reported usage once per transmission. Flag estimated limits and overruns. Verify a lost response retains its uncertain charge, including after restart.
  - [x] **T4.3.3 · Termination.** *Astra High* — Test cancellation before and after sending. Kill the test gateway mid-request, stop new calls, preserve holds and mark affected undecided attempts as infrastructure errors. Resume without replenishing spend.
  - Admission waits for the runner to persist each reservation. Token enforcement uses estimated input and bounded output. A forced gateway exit during a fake provider request produced `infra_error` and retained the uncertain charge after restart.
  - `pytest tests/ -m "not docker"` passed 228 tests. `pytest tests/ -m docker` passed 42 tests before the cancellation test was added. `pytest tests/docker/test_gateway.py` then passed all four gateway tests, for 43 distinct Docker tests. Ruff and mypy passed. Inference used fake providers.

<a id="task-t4-4"></a>

- [ ] **T4.4 · Preflight.** *Helium* — Build `harness doctor` and connect the gateway pilot in section 2.5.
  - [x] **T4.4.1 · Offline doctor.** *Helium* — Inspect isolation, effective resource limits, SELinux, images, disk headroom and stale resources. Follow section 4.3 and report uncertain ownership without deletion. Verify the offline command makes zero provider calls.
  - [x] **T4.4.2 · Live probe.** *Helium* — Require `--live` for a probe. Check identity, tool format, usage, output caps and configured quotas. Use stubs to test missing capabilities, an identity mismatch and separate two-request and 4,000-token ceilings.
  - [ ] **T4.4.3 · Pilot.** *Helium* — Prepare `experiments/pilot.yaml` with two practice trials, one worker and one attempt each. Check 20 transmissions and 60,000 provider tokens as pilot ceilings. Route the built-in host adapter via a scoped gateway client for this pilot. Keep the M1 smoke result separate. The updated route passed both practice trials with a stub upstream. Live verification remains open.

**Isolation boundary.** Docker internal networks can still reach appropriately configured host services. Docker also leaves CPU and memory unrestricted by default. Verify the effective settings on the intended worker. Keep control of the daemon with trusted code. [Docker networking](https://docs.docker.com/reference/cli/docker/network/create/) · [Resource constraints](https://docs.docker.com/engine/containers/resource_constraints/) · [Daemon security](https://docs.docker.com/engine/security/)

**Grading boundary.** Python submissions share a process with pytest in the first grader. A fresh container and report checks reduce accidental interference but cannot prove score integrity against a determined submission. Review surprising passes. Only consider an independent checker if adversarial scoring or strict input/output verification becomes a requirement. Limit the first release to reviewed workloads on a dedicated local worker.

### M5 — Multiple agents

<a id="task-t5-1"></a>

- [x] **T5.1 · CLI adapter.** *Helium* — Implement the containerized CLI adapter.
  - [x] **T5.1.1 · Launch contract.** *Helium* — Pin image, argv, workdir, prompt transport, scoped credential, gateway URL and outputs. Test a scripted CLI producing the expected file.
  - [x] **T5.1.2 · Process results.** *Helium* — Bound logs and preserve stop evidence, including exit status, runner signals and container OOM state. Verify the same status can represent different causes under section 3.1.

<a id="task-t5-2"></a>

- [ ] **T5.2 · Containerize ReAct.** *Helium* — Move ReAct into the same adapter path.
  - [ ] **T5.2.1 · Container parity.** *Helium* — Run the same adapter and scripted fixtures with host and container launch wiring. Compare output digests, logical usage and grades. Verify the container has no provider key or host Docker control.
  - [x] **T5.2.2 · Direct baseline.** *Helium* — Provide the task and editable starter files to one model call. Disclose ReAct access to additional files and tests. Verify only one call occurs and label its different capabilities.

<a id="task-t5-3"></a>

- [ ] **T5.3 · External adapters.** *Helium* — Integrate one external agent before adding any optional second adapter.
  - [x] **T5.3.1 · Compatibility.** *Helium* — Start with [mini-swe-agent](https://mini-swe-agent.com/latest/), a coding agent. Pin a working version or record the blocker. The image is a scaffold and the external package has no verified launch configuration.
  - [ ] **T5.3.2 · Integration.** *Helium* — Route the adapter through the gateway. Verify with fixtures that direct provider access and fallback inference paths are disabled.
  - [ ] **T5.3.3 · Practice checks.** *Helium* — Run both practice tasks. Verify gateway usage and file outputs. Optionally adapt [smolagents](https://huggingface.co/docs/smolagents/en/index), a Python agent library, through its own pinned non-interactive wrapper.

<a id="task-t5-4"></a>

- [x] **T5.4 · Compatibility matrix.** *Helium* — Publish supported task packs, tool visibility, prompt customization, usage source and enforcement mode per adapter. Use `unavailable` for metrics you cannot observe. **Test** missing tool logs never produce a zero error rate.

<a id="task-t5-5"></a>

- [x] **T5.5 · First résumé release.** *.1–.2 Helium · .3 Sol High · .4 Helium* — Deliver the first résumé release using B1. Keep private artifacts out of Git.
  - [x] **T5.5.1 · Freeze.** *Helium* — Freeze the B1 experiment card, split, digests, model policy, host profile, retry settings and both run ceilings in `experiments/agents.yaml`. Verify 60 planned trials and 30 pairs. Run B0 separately.
  - [x] **T5.5.2 · Run.** *Helium* — Execute the frozen descriptive pilot and retain every attempt. Reconcile trial and request counts, total usage, held charges, revision warnings and coverage. Report the paired interval with ten underlying tasks.
    - Completed cleanly in `runs/b1-a7ee0bc3` (8m16s, Cerebras `qwen-3.8-27b`, `max_output_tokens=8192`, `rpm=60`, `tpm=150000`, `0` unresolved holds, `30/30` valid pairs, `10/10` matched tasks, `Provisional: False`): `react` `73.3%` (`46.7%–100.0%`, `16,781.73` tok/success, `7.88s` median) vs `direct` `60.0%` (`30.0%–90.0%`, `6,858.83` tok/success, `1.54s` median); paired `direct − react = −13.33 pp`. Model revision metadata unavailable (unverified).
  - [x] **T5.5.3 · Review.** *Sol High* — Export only allowlisted per-trial fields and one sanitized trace excerpt. Check for private test data and seeded secrets. Document commands and limitations in the README.
    - Reviewed `b1-a7ee0bc3` and exported four files under `results/B1/b1-a7ee0bc3/`. Verified 60 unique trial keys, 30 pairs, the four allowed trial fields and one 12-event excerpt. Checked all four files against ten hidden test sources and credential patterns. Eight focused tests passed, including the seeded-secret and candidate-tampering checks. The direct arm is a separate baseline. The external-agent comparison remains pending.
  - [x] **T5.5.4 · Verify.** *Helium* — Recompute the paired table from the reviewed data in a clean checkout without credentials. Include only measured claims.
    - Verified with `env -i PATH="$PATH"`: recomputed from `results/B1/b1-a7ee0bc3/trials.json` with zero credentials — `react` `73.3%`, `direct` `60.0%`, `direct − react = −13.33 pp` (`60` trials, `10` tasks), matching `summary.json` identically.

**Exit check** — Demonstrate one real comparison under matched settings, with limitations and an auditable example. If the external adapter is unavailable, label any direct-generation comparison as a separate baseline, state the differing tool access and leave B1 pending. M6–M9 can follow after this release.

### M6 — Failure analysis and tool tasks

<a id="task-t6-1"></a>

- [x] **T6.1 · Trace metrics.** *Helium* — Calculate the metrics defined below from observed events.
  - [x] **T6.1.1 · Rates.** *Helium* — Compute tool, command and recovery rates. Include event references and counts. Verify zero denominators show unavailable.
  - [x] **T6.1.2 · Timeline.** *Helium* — Measure time to first edit, token stages and repetition flags. Verify no-edit and missing-telemetry trials remain distinct.

| Metric | Operational definition |
|---|---|
| Invalid tool rate | Unknown tool or schema-invalid invocation count divided by all requested invocations |
| Command failure rate | Nonzero command exits divided by completed commands. A failing test run alone does not determine trial failure. |
| Repetition flag | Same tool and canonical arguments three times consecutively without a workspace change or new result |
| Recovery rate | Failed tool calls followed by a success of the same tool within the next three tool calls, divided by failed calls in complete traces |
| Time to first edit | Active seconds to the first observed change in a declared output. Count no-edit trials separately. |
| Token use by stage | Sum model usage before the first edit and after it. Keep a separate no-edit bucket. |

<a id="task-t6-2"></a>

- [x] **T6.2 · Diagnose outcomes.** *Helium* — Separate measured outcomes from heuristics such as repetition. Allow multiple flags. A failed command alone does not explain a failed task. **Test** a useful repeated test after an edit, a genuine loop, a recovered error, a crash with incomplete logs and an unseen tool stream.

<a id="task-t6-3"></a>

- [x] **T6.3 · Tool pack.** *Helium* — Optional built-in ReAct tool pack. Apply the runner boundary in section 2.2. External CLI tool metrics are unavailable in this version.
  - [x] **T6.3.1 · Mock service.** *Helium* — Create fresh runner-owned scenario state per attempt. Inject the scoped tool interface. Verify a second attempt cannot observe earlier edits and private scenario files never enter the agent.
  - [x] **T6.3.2 · Scorer.** *Helium* — Score only runner-recorded events and final state plus the submitted answer. Test equivalent orders, wrong arguments, forbidden effects and a claimed success that conflicts with actual state.
  - [x] **T6.3.3 · Task pack.** *Helium* — Build one scenario at a time, ending with ten argument tasks and five stateful workflows. Verify each has passing and failing controls.
    - The 15 development scenarios have 16 accepted traces, including both read orders for the bin swap, and 15 rejected traces. The runner injects only public schemas and the scoped service callback into built-in ReAct. Run `uv run harness validate-pack tasks/tools` for the trusted controls and `uv run python -m pytest tests/docker/test_tool_pack.py` for the scripted ReAct checks.

<a id="task-t6-4"></a>

- [x] **T6.4 · Expand only after validation.** *Helium* — Grow the packs only after validating the earlier tasks.
  - [x] **T6.4.1 · API repairs.** *Helium* — Write five API tasks one at a time. Require each to pass the T3.2 validation process.
  - [x] **T6.4.2 · Data repairs.** *Helium* — Repeat for five data-processing tasks. Report 20 coding and 15 tool tasks separately. Optional web tasks use frozen local fixtures.
    - Recorded separate inventories for 20 coding tasks and 15 tool tasks in `experiments/m6_inventory.json`. Each of the ten new development repairs passed two rounds of `validate_task` in six fresh Docker graders per repair. Reference overlays passed and both negative controls failed with matching test IDs. The original B1 plan still selects ten tasks. The regression suite passed 249 non-Docker and 44 Docker tests. Ruff and mypy passed.

**Example trace for the viewer** — On `cursor_pages`, the agent runs a failing public test, edits the cursor loop, reruns the same command and passes the public test. The hidden empty-page case still fails. Show the edit and the hidden failure next to each other. The rerun follows a workspace change, so the repetition flag stays off.

### M7 — Controlled experiments

<a id="task-t7-1"></a>

- [x] **T7.1 · Budget sweep.** *Helium* — Generate arms from a declared list of token caps. Assert that the only changed limit is the token cap. Keep the agent, tools, model, sampling, task schedule policy and time caps fixed. **Test** reject accidental changes to the call limit.

<a id="task-t7-2"></a>

- [x] **T7.2 · One ablation.** *Helium* — The scripted practice run in `experiments/reminder.yaml` exercises detection, usage and reporting. A measured live effect remains unknown.
  - [x] **T7.2.1 · Detection.** *Helium* — Recognize three identical tool requests with no new result or workspace change. Test that an edit resets the count.
  - [x] **T7.2.2 · Intervention.** *Helium* — Inject one concise reminder to change strategy. Charge all additional tokens and log the trigger. Verify at most one reminder per trial and none in the baseline.

<a id="task-t7-3"></a>

- [ ] **T7.3 · Extend selectively.** *Helium* — Try planning, reflection or context compression one at a time. Freeze changes on practice data. Reserve a new held-out pack if earlier results influenced design. **Test** a manifest comparison lists every changed variable.

<a id="task-t7-4"></a>

- [x] **T7.4 · Trade-offs.** *Helium* — Reports include descriptive mean costs and dominance. The offline viewer plots B1 success against actual token use and active time. Mark an arm as dominated if another achieves at least its success rate at equal or lower cost and strictly improves one dimension. Label this as a descriptive comparison and show uncertainty.

### M8 — Offline dashboard

<a id="task-t8-1"></a>

- [x] **T8.1 · Analytics.** *Helium* — Optional optimization. First measure a representative viewer query against the shared JSON analysis path. Skip both steps unless measured latency warrants an index. Record the query and decision.
  - Measured `build_report(Path("runs/b1-a7ee0bc3"))` across all 60 trials: **`57.09 ms`** — **decision: skip DuckDB** (`T8.1.1` and `T8.1.2` skipped).
  - [ ] **T8.1.1 · Import.** *Helium* — If needed, add DuckDB and key trial, attempt, event, grade and usage rows by full identity. Verify idempotent imports and measure the same query again.
  - [ ] **T8.1.2 · Rebuild.** *Helium* — Rebuild the temporary index from artifacts. Compare results with the JSON path and verify the viewer works when the index is absent.

<a id="task-t8-2"></a>

- [x] **T8.2 · Viewer.** *Helium* — Build a portable HTML viewer with verified public scores and separate synthetic traces. The default viewer must run without DuckDB.
  - [x] **T8.2.1 · Overview.** *Helium* — Show the pass-rate difference, interval, coverage and budget. Verify values match the summary.
  - [x] **T8.2.2 · Navigation.** *Helium* — Link the task heatmap, efficiency plot and failure breakdown. Select an arm and verify that each public repeat and outcome is visible.
  - [x] **T8.2.3 · Trace comparison.** *Helium* — Synchronize two synthetic timelines by event number to show tool results, edits, usage and grade evidence. Verify truncated or missing telemetry is labeled.

<a id="task-t8-3"></a>

- [x] **T8.3 · Demo.** *Helium* — Make the demo self-contained after setup.
  - [x] **T8.3.1 · Bundle.** *Helium* — Package labeled synthetic examples of a success, wrong answer, loop, limit and resolved infrastructure retry. Verify no raw private data is included.
  - [x] **T8.3.2 · Offline check.** *Helium* — Use safe text rendering and disable command execution. Start `make demo` without credentials, network or Docker. Verify a divergent task is within two clicks.

### M9 — Publish the evidence

<a id="task-t9-1"></a>

- [x] **T9.1 · Export.** *.1 Sol High · .2 Helium* — Automate the reviewed export from M5.
  - [x] **T9.1.1 · Allowlist.** *Sol High* — Implement `harness export RUN_ID`. Exclude raw requests, sensitive tool output, credentials, environment data and private tests. Check nested seeded secrets are absent.
    - `harness export RUN_ID` prepares the private B1 candidate. After inspection, `harness export RUN_ID --publish-reviewed` rebuilds the four allowed files and checks byte equality before publication. A temporary offline export of `b1-a7ee0bc3` matched all four reviewed files exactly. Nested seeded secrets, private tests and extra files stayed out. Candidate tampering blocked publication. Pytest passed 255 non-Docker and 44 Docker tests. Ruff and mypy passed.
  - [x] **T9.1.2 · Distribution.** *Helium* — Review licenses and permitted data fields. Confirm the bundle declares which reproduction modes it supports.

<a id="task-t9-2"></a>

- [x] **T9.2 · Verify.** *Helium* — Make report regeneration independently testable.
  - [x] **T9.2.1 · Rebuild.** *Helium* — Implement `make verify-results` and compare the exact trial schedule, allowed outcomes, coverage, estimates and intervals with the published table. Validate the card and sanitized trace. Attempt selection requires the private archive.
  - [x] **T9.2.2 · Negative control.** *Helium* — Alter a temporary copy of one record. Confirm verification detects the change and an untouched copy still passes.

<a id="task-t9-3"></a>

- [ ] **T9.3 · Release.** *Helium* — Complete the section 7 publication checklist.
  - [ ] **T9.3.1 · Clean checkout.** *Helium* — Run the documented demo and report rebuild with no credentials. Verify all links and commands.
  - [ ] **T9.3.2 · Release notes.** *Helium* — Walk through one unexpected result and its limits. Verify the code and pack revisions match the release tag before publishing.

## 6. Experiment plan

### 6.1 Freeze the comparison

Before any scored live run, commit a short experiment card with the question, primary metric, arms, task and split digests, repeat count, budget policy, model settings, coverage rule, retry policy, seeds, exclusions and intended plots. Declare one primary comparison. Label all other comparisons exploratory. Keep practice, development and held-out evaluation tasks separate. Never tune on the held-out set.

**B1 is a descriptive pilot.** The ten tasks exercise different repairs within a single-workstation budget. Repeats measure within-task variation. The independent task count is at most ten. Report the observed interval width and avoid population-wide rankings. If the interval is too wide to answer the declared question, plan more independent tasks for a subsequent study. Choose the split before freezing. Use `development` if B1 informs later design. Use `heldout` for an untouched comparison and document any later reuse.

**Recommended M7 study after the M5 comparison** — Does a single loop reminder change the task-averaged success rate of ReAct at a fixed token budget? Record the paired difference in percentage points. Also report reminder frequency, repeated calls, active time and tokens per success. If the reminder rarely triggers, report the count. Keep tasks without a trigger eligible for the primary analysis under the same coverage rules.

| Study | Arms and controls | Trials at the proposed size |
|---|---|---:|
| B0 · Validity | Run the checks in section 7, then two practice tasks × one repeat per arm | 2 per arm for the smoke test |
| B1 · Agents | ReAct and one external agent, one provider and model, 10 coding tasks × 3 repeats | 60 |
| B2 · Budgets | One agent, 5k / 15k / 30k total tokens, 10 calls and 300 active seconds throughout, 10 tasks × 3 repeats | 90 |
| B3 · Ablation | Baseline and reminder, 15k tokens, 10 calls, 300 active seconds, 10 held-out tasks × 5 repeats | 100 |
| B4 · Models | Optional, one agent and provider, three available models, 20 coding tasks × 3 repeats | 180 |

Use B1 and B2 on development tasks if they inform B3. For a limited task budget, freeze the ablation first and use the same ten untouched tasks for the predeclared studies without intermediate tuning. Report overlap. A human decision based on an earlier scored result makes later reuse exploratory. Never count shared trials twice.

#### Cost planning

Let `N` be planned trials, `A` total attempts allowed per trial, `C` calls allowed per attempt and `R` total transmissions per call. The uncapped transmission bound is `N × A × C × R`. For mixed limits, sum the bound per trial. Logical token allowance is the sum of each trial’s effective token limit times `A`. Retry traffic can consume additional provider tokens. Price only measured usage with a dated pricing basis.

The following planning examples use `C = 10`, `R = 4` and one physical attempt per trial. B1 and B4 use 30,000 tokens per trial in this illustration. Recalculate from the frozen manifest.

| Study | Trials | Logical calls | Transmission bound | Logical token allowance |
|---|---:|---:|---:|---:|
| B1 | 60 | 600 | 2,400 | 1,800,000 |
| B2 | 90 | 900 | 3,600 | 1,500,000 |
| B3 | 100 | 1,000 | 4,000 | 1,500,000 |
| B4 | 180 | 1,800 | 7,200 | 5,400,000 |

B2 uses `30 × (5,000 + 15,000 + 30,000) = 1,500,000` logical tokens. For B1 with `max_attempts: 2` the uncapped figures become 1,200 logical calls, 4,800 transmissions and 3,600,000 logical tokens. A smaller configured request cap wins. A token cap may stop the run earlier.

Example B1 policy fragment for a single attempt per trial, subject to the operator’s actual allowance. Run-wide caps apply cumulatively, including retries and resumes. An exact token ceiling depends on the counting support described in section 3.2.

```yaml
max_attempts: 1
max_transport_attempts: 4
max_upstream_requests: 750
max_total_tokens: 1800000
```

The planner must print both the uncapped estimate and configured ceilings before launch. Use observed throughput from the live practice pilot to estimate duration, including setup, waits and grading. The offline smoke run cannot measure provider throughput. Keep probe, B0 and pilot usage separate from B1 but count them against the account allowance.

### 6.2 Compute the report

1. Collapse attempts to trials using section 3. Report all attempts and retry costs separately. Reconcile planned trials with valid, unresolved and pending counts.
2. For each task, divide passes by valid trials. A task with zero valid trials has no estimate. Report it explicitly.
3. Average the available task rates with equal task weight. Report valid/planned trials and represented/planned tasks per arm. Show every outcome count. Never turn an undefined rate into zero.
4. For a paired comparison, match the same task digest and repeat index in both arms. Keep only pairs with valid outcomes on both sides. Report dropped pairs and reasons. Compute each task's mean of B minus A across matched repeats, then average the task differences. A standalone score difference can differ from this paired estimate.
5. For a 95% percentile interval, resample the represented tasks with replacement 10,000 times using seed 42. Carry each task's repeats together. For a difference, resample the task differences as pairs. Take the 2.5th and 97.5th percentiles with linear interpolation. Store the seed and method. Report differences in percentage points.
6. For a paired comparison use valid matched pairs divided by planned pairs and tasks with at least one valid pair divided by planned tasks. Mark provisional when either fraction is strictly below the threshold, default 90%. Compare unrounded ratios. Exactly 27/30 pairs and 9/10 tasks meet the threshold, while 26/30 pairs do not. Report no comparison for zero valid pairs. Flag small task sets and constant task scores or differences. A collapsed interval offers little information about uncertainty beyond the observed tasks.
7. Interpret the interval as variation across the evaluated task mix under the resampling assumptions. Closely related tasks can share failure modes. If several tasks share one repository, add a sensitivity analysis resampling repositories together. A few hand-written tasks cannot justify a universal agent ranking.

**Worked example using synthetic trials**

| Task | A, repeats 0 and 1 | B, repeats 0 and 1 | Paired B − A |
|---|---|---|---:|
| Cursor | pass, fail | pass, pass | +50 pp |
| Cache | pass, infra | fail, pass | −100 pp |
| Time | fail, fail | fail, pass | +50 pp |

A scores `(0.5 + 1 + 0) / 3 = 50.0%`. B scores `(1 + 0.5 + 0.5) / 3 = 66.7%`. The paired difference is `(50 − 100 + 50) / 3 = 0 pp` because the second Cache repeat has no valid A result. Five of six pairs remain, or 83.3%. Mark this comparison provisional. Turn these values into regression tests.

### 6.3 Report efficiency, cost and reliability

- **Tokens per success** equals total prompt plus completion tokens over all valid selected trials, including failed trials, divided by passes. If no trials pass, show unavailable. If usage is incomplete, report coverage and withhold the complete-cost metric.
- **Provider consumption** includes all actual upstream attempts, including infrastructure retries. List unknown charges separately. Report money only with a recorded pricing source, units and date.
- **Latency** includes median and p95 active time, wall time, inference, tools, quota waits and grading. Show sample counts. Overlapping time categories need not sum to wall time.
- **Reliability** includes crash and limit rates, unresolved trials, retried trials, pending work and per-task coverage. Show best- and worst-case rates with unresolved trials treated as successes and failures as a sensitivity check, separate from the primary estimate.

### 6.4 README result template

Leave unmeasured cells blank. Separate coding and tool packs. Include the exact model, date, manifest, pack revision and budget above each table.

| Arm | Valid / planned | Tasks represented | Pass rate with 95% CI | Tokens / success | Median active time | Unresolved |
|---|---:|---:|---:|---:|---:|---:|
| ReAct | | | | | | |
| External agent (B1) or ReAct + reminder (B3) | | | | | | |

Under the table, show the paired change with interval, matched coverage, improved and regressed task IDs, one trace illustrating each direction if available, and the most important limitation. Distinguish a measured association from a causal explanation.

## 7. Release checklist

### Validity checks

Run the applicable keyless checks in CI and before each benchmark. Use controlled fixtures for network and failure tests. At M5, apply the export check to the small reviewed release. M9 automates it for full bundles.

| Check | Required observation |
|---|---|
| Oracle and null solvers | All references pass and all starters fail |
| Incomplete fix | At least one meaningful hidden check fails per task |
| Host test collection | Only tests under `tests/` are discovered |
| Stray agent configuration | Undeclared files are absent from the grader |
| Premature exit without a complete report | The fixture is rejected under the reviewed-workload protocol |
| Same exit 137 with differing evidence | Enforced limit, verified infrastructure loss and unresolved cause remain distinct |
| Hard interruption or daemon failure | Only verified abandoned harness resources are reconciled. Repeated cleanup is harmless. |
| Changed provider metadata | Identity mismatch pauses dispatch. Fingerprint drift is flagged. Missing revision stays unknown. |
| Run cap or gateway crash | No dispatch beyond reservations and no budget refill on resume |
| Wrong split or reserved output | Validation fails before dispatch |
| Provider always unavailable | All unresolved after bounded retries, pass rate unavailable |
| Correct file at timeout | Correctness recorded separately, primary outcome is a limit failure |
| Same request twice at different indices | Two distinct recorded calls |
| Matching fixture replay | Identical outcomes and zero upstream calls |
| Changed prompt or missing replay entry | Explicit divergence, zero upstream calls |
| Interrupted run and resume | No duplicate scored trial and no lost attempt history |
| Competing requests for the final call | At most one request admitted |
| Changed hidden fixture | Resume refused and comparison flagged |
| Synthetic statistics example | 50.0%, 66.7%, 0 pp paired change, 5/6 coverage |
| Sanitized bundle | No seeded secrets, private tests or authentication headers |

These fixtures test specific failure cases. The same-process grader provides no guarantee against a submission deliberately manipulating the test process. Disclose this limit with each published result.

### Reviewer path

The finished repository should offer three independent ways to inspect the work.

```bash
# Install locked dependencies once.
make setup

# Inspect the bundled example locally. No provider or Docker required.
make demo

# Recalculate published numbers from the reviewed export.
make verify-results

# Exercise the entire local pipeline with Docker and scripted model replies.
make images
uv run harness doctor
uv run harness run experiments/smoke.yaml
```

### Publication checklist

- [x] README opens with the research question, one measured finding and one chart with uncertainty.
- [ ] Include the architecture diagram, a short demo recording and a link to a divergent trace.
- [x] Document prerequisites, exact commands, version pins and separate offline and live instructions.
- [x] Show how to add a file-defined task, an adapter and a scorer.
- [ ] Publish experiment cards, task provenance, reviewed records, report and reproduction commands. State whether the bundle supports report regeneration, model-call replay or both.
- [x] Describe grading limits, host isolation assumptions, model drift, possible public-task exposure, missing data and sample size.
- [x] Confirm the demo and report rebuild work on a fresh checkout with no provider credentials.
- [x] Keep résumé claims tied to artifacts. Count independent tasks, trials and upstream calls separately. Report an improvement only if supported by the measured comparison.

**Résumé template after verification**

> Built a Python and Docker evaluation harness for [N] coding agents across [T] tasks and [R] trials, with isolated grading, resumable execution and offline trace replay. Compared [arm A] with [arm B] at [budget] tokens per trial and reported the paired difference with a task-level confidence interval.

If the result is inconclusive, lead with the system, the scale and the measured uncertainty. For an interview, choose an unexpected result you can reproduce and explain.
