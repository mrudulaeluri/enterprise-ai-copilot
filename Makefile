.DEFAULT_GOAL := check
.PHONY: setup format lint format-check typecheck test check

# Install the locked dependencies and the git hooks
setup:
	cd backend && uv sync --locked
	cd backend && uv run --locked pre-commit install --install-hooks

# Format code and apply safe lint fixes
format:
	cd backend && uv run --locked ruff check --fix .
	cd backend && uv run --locked ruff format .

lint:
	cd backend && uv run --locked ruff check .

format-check:
	cd backend && uv run --locked ruff format --check .

typecheck:
	cd backend && uv run --locked mypy

test:
	cd backend && uv run --locked pytest

# Run every quality check; stops with an error if any of them fails
check: lint format-check typecheck test
