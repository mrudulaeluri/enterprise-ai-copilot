.DEFAULT_GOAL := check
.PHONY: setup format lint format-check typecheck test check up down reset logs test-integration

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

# Create .env on first use. The rule has no prerequisites, so an existing file is
# never overwritten.
.env:
	cp .env.example .env

# Build and start the local stack, wait until it is healthy and print its address
up: .env
	docker compose up --build --detach --wait --wait-timeout 180
	@echo "API: http://$$(docker compose port api 8000)"

# Stop the local stack and keep its data
down: .env
	docker compose down

# Stop the local stack and delete its data
reset: .env
	docker compose down --volumes

# Follow the logs of the local stack
logs: .env
	docker compose logs --follow

# Run the tests that need the running database (start it with "make up")
test-integration: .env
	cd backend && uv run --locked pytest -m integration --no-cov
