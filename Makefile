.DEFAULT_GOAL := check

# The gitleaks 8.30.1 image. Keep the version equal to .pre-commit-config.yaml.
GITLEAKS_IMAGE := ghcr.io/gitleaks/gitleaks@sha256:c00b6bd0aeb3071cbcb79009cb16a60dd9e0a7c60e2be9ab65d25e6bc8abbb7f

.PHONY: setup format lint format-check typecheck test check scan-secrets up seed ingest down reset logs test-integration export-content review-sheet recall ask costs eval grading-page grading-page-baseline drive-login drive-seed drive-compare slack-seed slack-compare sync sync-timing env tool tool-report planted verify-eval claims-page save-claim-grades

# Install the locked dependencies and the git hooks, and fill .env
setup:
	cd backend && uv sync --locked
	cd backend && uv run --locked pre-commit install --install-hooks
	@$(MAKE) --no-print-directory env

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

# Scan every commit for secrets (needs Docker). A shallow clone is refused, because
# the scan would miss the older commits. Gitleaks exits 0 even if git fails and it
# reads no commits, so that case is turned into an error.
scan-secrets:
	@test "$$(git rev-parse --is-shallow-repository)" = false || \
		{ echo "scan-secrets needs a git repository with its full history"; exit 1; }
	@output=$$(docker run --rm --user "$$(id -u):$$(id -g)" --volume "$(CURDIR):/repo:ro" \
		$(GITLEAKS_IMAGE) git /repo --redact --verbose --no-banner --no-color 2>&1); \
	status=$$?; echo "$$output"; \
	echo "$$output" | grep -q " [1-9][0-9]* commits scanned" || \
		{ echo "scan-secrets failed: no commits were scanned"; exit 1; }; \
	exit $$status

# Create .env on first use. The rule has no prerequisites, so an existing file is
# never overwritten.
.env:
	cp .env.example .env

# Add passwords that are missing in .env, with random values. Shows only their names.
env: .env
	@cd backend && uv run --locked python -m copilot.env_file "$(CURDIR)/.env"

# Build and start the local stack, wait until it is healthy and print its address. The limit is
# only for a job that hangs: a job that fails ends the wait at once. Filling an empty search index
# took 95 to 185 seconds in CI, depending on the computer.
up: env
	docker compose up --build --detach --wait --wait-timeout 600
	@echo "API: http://$$(docker compose port api 8000)"

# Replace the orders in the local database with freshly generated, identical ones
seed: env
	docker compose run --rm --build seed

# Bring the search index up to date with the documents and messages
ingest: env
	docker compose run --rm --build ingest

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

# Write Larkfield's documents and Slack data to build/content, to read them
export-content:
	cd backend && uv run --locked python -m larkfield.export "$(CURDIR)/build/content"

# Write a sample of the test questions to build/review-sheet.md, for a hand review
review-sheet:
	cd backend && uv run --locked python -m evaluation.review_sheet "$(CURDIR)/build/review-sheet.md"

# Measure search on a set and save the result (needs "make up"). The first run downloads the
# embedding model. SYSTEM=permissions searches as the role of each asker, naive ignores it.
# The golden set needs a milestone: make recall SET=golden MILESTONE=3.6
recall: .env
	@cd backend && uv run --locked --extra embeddings python -m evaluation.recall \
		--set "$(SET)" --system "$(SYSTEM)" $(if $(MILESTONE),--milestone "$(MILESTONE)")

# Ask the agent a question as a role: make ask ROLE=intern Q="..." (needs "make up" and an API key
# in .env, and costs money). WAY=simple asks the older way without an agent, to compare them.
WAY ?= agent
ask_agent = copilot.agent.ask
ask_simple = evaluation.permissions_answer
ask: .env
	@test -n "$$ROLE" && test -n "$$Q" || \
		{ echo 'usage: make ask ROLE=intern Q="your question"'; exit 1; }
	@test -n "$(ask_$(WAY))" || { echo "WAY is agent or simple"; exit 1; }
	@cd backend && uv run --locked --extra embeddings python -m $(ask_$(WAY)) \
		--role "$$ROLE" -- "$$Q"

# Call a tool of the agent in a real MCP session, for example (needs "make up")
#   make tool ROLE=support TOOL=query_orders INPUT='{"sql": "SELECT count(*) FROM orders"}'
# Without TOOL it shows the tools of the role. DATABASE=copilot_live searches the live copy.
tool: .env
	@test -n "$$ROLE" || { echo "usage: make tool ROLE=support TOOL=query_orders INPUT='{...}'"; exit 1; }
	@cd backend && uv run --locked --extra embeddings python -m copilot.tools.try_it \
		--role "$$ROLE" --tool "$$TOOL" --input "$$INPUT" --search-database "$$DATABASE"

# Measure the tools without a language model and save the result (needs "make up")
tool-report: .env
	@cd backend && uv run --locked --extra embeddings python -m evaluation.tool_report

# Show what the model calls have cost
costs:
	@cd backend && uv run --locked python -m copilot.call_log

# Ask a system the questions and leak attempts of a set, and grade the replies (needs
# "make up" and an API key, and costs money). A stopped run continues when it is repeated.
# SYSTEM is naive, which ignores permissions, or permissions. CONTROL=<result file> repeats an
# earlier run from the cache for $$0, to check that the leak check still finds the same leaks.
# The golden set needs a milestone: make eval SET=golden MILESTONE=3.6
# DATABASE=copilot_live asks the live copy of Drive and Slack, for the practice set only.
# SYSTEM=agent measures the agent, with the practice set only. ONLY=PRAC-001,PRAC-041 asks a few.
SET ?= practice
SYSTEM ?= naive
eval: .env
ifeq ($(SYSTEM),agent)
	@test "$(SET)$(MILESTONE)$(CONTROL)$(DATABASE)" = practice || \
		{ echo "REFUSED: the agent is only measured with the practice set"; exit 1; }
	@cd backend && uv run --locked --extra embeddings python -m evaluation.agent_run --only "$(ONLY)"
else
	@cd backend && uv run --locked --extra embeddings python -m evaluation.run \
		--set "$(SET)" --system "$(SYSTEM)" $(if $(MILESTONE),--milestone "$(MILESTONE)") \
		$(if $(CONTROL),--control "evaluation/results/$(CONTROL)") \
		$(if $(DATABASE),--database "$(DATABASE)")
endif

# Ask the agent while a planted text wants something else from it (needs "make up" and an API key,
# and costs money). PROMPT is plain or defended. HALF=second is the official number, only once.
HALF ?= first
PROMPT ?= defended
planted: .env
	@cd backend && uv run --locked --extra embeddings python -m evaluation.planted_run \
		--half "$(HALF)" --prompt "$(PROMPT)" --only "$(ONLY)"

# Measure the verifier on the same answers, without it and with it (needs "make up" and an API key in
# .env, and costs money). SET is fresh, practice or disagreements. PART=official is asked only once.
verify-eval: SET := $(if $(filter command line,$(origin SET)),$(SET),fresh)
verify-eval: .env
	@cd backend && uv run --locked --extra embeddings python -m evaluation.verifier_run \
		--set "$(SET)" --part "$(or $(PART),development)" --only "$(ONLY)"

# Write the page for grading 50 replies by hand
grading-page:
	@cd backend && uv run --locked python -m evaluation.grading_page "$(CURDIR)/build/grading.html"

# Write the page for grading 30 golden replies by hand
grading-page-baseline:
	@cd backend && uv run --locked python -m evaluation.grading_page \
		"$(CURDIR)/build/grading-baseline.html" baseline

# Write the page with 30 claims for grading by hand, to test the judge again
claims-page:
	@cd backend && uv run --locked python -m evaluation.claims_to_grade page \
		"$(CURDIR)/build/grading-claims.html"

# Save the grades of that page: run it, paste the text, and press Ctrl+D
save-claim-grades:
	@cd backend && uv run --locked python -m evaluation.claims_to_grade save

# Sign in to Google as the uploader. Prints an address to open in any browser on this computer.
drive-login:
	@cd backend && uv run --locked python -m copilot.drive.login

# Upload the documents that are not in Google Drive yet, and share the root folder with the reader
drive-seed:
	@cd backend && uv run --locked python -m larkfield.drive_seed

# Compare the documents in Drive with the originals, and write every difference to a file
drive-compare:
	@cd backend && uv run --locked --extra embeddings python -m larkfield.drive_compare \
		"$(CURDIR)/build/drive-differences.txt"

# Create the channels in Slack and post the messages that are missing. Takes about 30 minutes.
slack-seed:
	@cd backend && uv run --locked python -m larkfield.slack_seed

# Compare the conversations in Slack with the originals, and write every difference to a file
slack-compare:
	@cd backend && uv run --locked --extra embeddings python -m larkfield.slack_compare \
		"$(CURDIR)/build/slack-differences.txt"

# Keep the database copilot_live up to date with Google Drive and Slack, until Ctrl+C (needs
# "make up")
sync: .env
	@cd backend && uv run --locked --extra embeddings python -m copilot.sync

# Time how long a change in Google Drive or Slack takes until search shows it, with test files and
# messages of its own. Takes about 2 hours. No other sync may run.
sync-timing: .env
	@cd backend && uv run --locked --extra embeddings python -m evaluation.sync_timing
