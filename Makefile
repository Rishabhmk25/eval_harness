.PHONY: setup test lint images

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
