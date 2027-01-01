.PHONY: setup test lint images demo verify-results

setup:
	uv sync --locked

test:
	uv run python -m pytest tests/ -m "not docker"

lint:
	uv run ruff check harness tests
	uv run mypy harness

images:
	uv run python scripts/retain_images.py
	docker build -t eval-harness-grader:base -f docker/grader/Dockerfile docker
	docker build -t eval-harness-react:base -f docker/react/Dockerfile docker
	uv run python docker/gateway/build.py

demo:
	uv run python -m harness.dashboard.app

verify-results:
	uv run python -m scripts.verify_results results/B1/b1-a7ee0bc3
	uv run python -m scripts.benchmark_chart --check
	uv run python -m scripts.output_limit
	uv run python -m scripts.publish_followups
