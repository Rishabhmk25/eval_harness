.PHONY: setup test lint images demo verify-results

setup:
	uv sync --locked

test:
	uv run python -m pytest tests/ -m "not docker"

lint:
	uv run ruff check harness tests
	uv run mypy harness

images:
	docker build -t eval-harness-grader:base -f docker/grader/Dockerfile docker
	docker build -t eval-harness-react:base -f docker/react/Dockerfile docker
	uv run python docker/gateway/build.py

demo:
	uv run python -c "import json; from pathlib import Path; from harness.dashboard.app import build_overview, load_bundle; print(json.dumps(build_overview(load_bundle(Path('fixtures/demo/bundle.json'))), indent=2))"

verify-results:
	uv run python -m scripts.verify_results results/B1/b1-a7ee0bc3
