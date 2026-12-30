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

## Docker images

```bash
make images
```

No provider credentials are required for setup, linting, unit tests, or offline Docker checks.
