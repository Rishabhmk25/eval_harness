# Multi-file development repairs

Five original Python repair tasks exercise contracts between modules. Each task supplies a prompt, two editable starter modules, a public example, hidden grading tests, a reference implementation, and a plausible incomplete repair. All use the Python standard library. The grading tests are public in this repository and withheld from the agent workspace.

| Task | Modules | Failure the incomplete repair misses |
| --- | --- | --- |
| [Build waves](build_waves/task.yaml) | Dependency closure and parallel scheduling | A dependency outside the rebuild set is already cached. Waiting for it can create a false cycle. |
| [Capacity calendar](capacity_calendar/task.yaml) | UTC occupancy events and availability search | An existing reservation may span the start of the search window. |
| [Chunked import](chunked_import/task.yaml) | Incremental UTF-8 decoding and CSV parsing | Pairing columns with a short or long row can silently lose fields. |
| [Inventory sync](inventory_sync/task.yaml) | Version tracking and net-change reporting | A conflicting replay can arrive after a newer version has superseded it. |
| [Invoice credits](invoice_credits/task.yaml) | Exact apportionment and sequential credits | Later credits must use the remaining balance of each eligible line. |

## Validate

Run from the repository root after `make setup` and `make images`.

```bash
uv run harness validate-pack tasks/multifile
uv run python -m pytest -q tests/docker/test_multifile.py
uv run harness plan experiments/multifile.yaml
```

The first command checks the reference, starter, and incomplete solutions twice in fresh graders. The second overlays only one reference module at a time on the starter. Both partial repairs must fail the expected tests on every task. The last command resolves a separate 30-trial live plan without dispatching it.

The controls establish that each module matters to the supplied solutions. They do not measure how hard the tasks are for a model. These tasks were designed after reviewing B1 and are development data. Neither output-limit study used them.
