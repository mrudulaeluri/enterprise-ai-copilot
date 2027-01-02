# Enterprise AI Copilot

[![CI](https://github.com/mrudulaeluri/enterprise-ai-copilot/actions/workflows/ci.yml/badge.svg?branch=main)](https://github.com/mrudulaeluri/enterprise-ai-copilot/actions/workflows/ci.yml)

Status: in progress

A permission-aware assistant for Larkfield Logistics, a fictional company. It
will answer questions from Google Drive, Slack and PostgreSQL, and will filter
content by the asker's role before any text reaches the model.

The assistant has no chat and no login yet. The repository currently contains a FastAPI
service with two health endpoints, a PostgreSQL database with the pgvector extension, a
search index that only returns what the asker's role may read, a sync that keeps a live copy of a
Google Drive folder and a Slack workspace, an agent with three tools that answers questions with
sources on the command line, synthetic data for Larkfield, and the project's quality checks.

## Getting started

You need git, make, [uv](https://docs.astral.sh/uv/) and Docker with Compose. uv
downloads Python 3.12 if it is missing.

```sh
make setup   # install dependencies and git hooks, and fill .env
make check   # run lint, format check, type check and unit tests (no Docker needed)
```

CI runs `make check`, the file hygiene hooks, a secret scan of the full git history
(`make scan-secrets`) and the integration tests on every pull request.

## Local stack

```sh
make up      # build and start everything, then print the API address
make seed    # load the synthetic orders again (make up already does this)
make ingest  # update the search index (make up already does this)
make down    # stop, keep the data
make reset   # stop and delete the local data
```

`make setup` and `make up` create `.env` from `.env.example` if it is missing, and add random passwords for the
two users that query orders. They show only the names of what they added. Edit `.env` to
change the ports, which are only open on 127.0.0.1. The database admin password
is set when the data is first created, so run `make reset` after changing it.

`make logs` follows the logs, and `make test-integration` runs the tests that
need the running database.

| Endpoint | Meaning |
| --- | --- |
| `GET /health/live` | 200 while the process is running. Does not use the database. |
| `GET /health/ready` | 200 if the database answers and pgvector is installed, otherwise 503. |

The API connects as `copilot_app`, a database user that cannot create tables, can only read
the search index and is not exempt from row-level security. Only the one-time jobs `migrate`, `seed` and
`ingest` get the admin user. The first `make up` downloads PyTorch and an embedding
model for the `ingest` image, so it takes a few minutes.

## Larkfield's data

Everything about Larkfield is invented. The data lives in
`backend/src/larkfield/data`:

- `company.yaml` and `facts/`: offices, employees and 292 facts, each with an access label
- `unanswerable.yaml`: plausible topics that the data says nothing about
- `customers.yaml`: the 60 customers of the orders database
- `documents/`: 132 documents written one by one, in one folder per access label
- `recurring/`: 13 series of reports, notes and newsletters, which add 165 documents
- `slack/`: 12 public and private channels with about 1,200 messages

A generator adds 5,000 orders and 400 refunds. Every run gives the same orders,
documents and messages. To read them, run `make export-content` and open
`build/content`. To check the files and see how much they contain, run
`uv run python -m larkfield.check` in `backend`.

[docs/content.md](docs/content.md) explains how documents and messages refer to facts.

## Search

`make up` also splits the documents and messages into chunks, embeds them with a
model that runs on the CPU and stores them in PostgreSQL. Search returns the closest chunks for a
question that the asker's role may read. The API does not offer it yet, because there is no login
that proves the role. [docs/search.md](docs/search.md) explains how it works and how it is measured.

## Answers

`make ask ROLE=intern Q="..."` gives a question to an agent. Our code searches first, and the agent answers or uses more
tools. It writes short claims with sources. It never learns the role, which our own program fixes for the session. Code
limits its rounds, calls, tokens and time, drops claims without a source, and takes out links.
[docs/agent.md](docs/agent.md) explains it.

Then a verifier checks each claim against its sources. It removes or shortens what they do not say, and if sources
disagree, the reader sees both values with author and date. [docs/verifier.md](docs/verifier.md) explains it, and
`COPILOT_VERIFIER=false` turns it off.

The roles are intern, support, manager and admin. It needs an Anthropic API key in `.env`, and it costs money. Each run
and all runs together have a budget, and `make costs` shows what was spent. `WAY=simple` asks the older way, with one
search for the 5 closest chunks, see [docs/answers.md](docs/answers.md).

## Permissions

Every document and channel has an access label, and
[docs/permissions.md](docs/permissions.md) shows which role may read which one. Two independent
locks enforce it before any text reaches the model: the search query filters by label, and
PostgreSQL's row-level security hides the other rows from the API's database user. Both also hide Google Drive
or Slack if its access was not checked in the last 15 minutes, for example because the sync has stopped.

## Tools for the agent

An MCP server offers `search_documents`, `search_slack` and `query_orders`. The role is fixed when a session
starts, and no tool has an input for it. Support and manager can query orders with SQL, which passes our own check
and then runs as a database user that can only read the rows and columns of the role. Support never sees the
internal cost or a key account.

```sh
make tool ROLE=support TOOL=query_orders INPUT='{"sql": "SELECT count(*) FROM orders"}'
```

There is no login yet, so only local programs can start a session.
[docs/tools.md](docs/tools.md) explains the tools, the locks and the limits.

## Google Drive and Slack

`make sync` keeps a second database, `copilot_live`, up to date with a folder in Google Drive and a
Slack workspace. In Drive, the top folder of a file decides who may find it, so moving a file changes
its readers. In Slack, the channel of a message decides. The results below do not use the live copy.

The goal is that every change takes effect in search in less than 5 minutes. In the official timing all 275
changes did. Single changes took 0.6 to 1.0 seconds in Slack and 13 to 26 seconds in Drive, as medians for each
kind. If an event was lost, the slowest one took 239 seconds. [docs/sync-timing.md](docs/sync-timing.md) has all
numbers and what was not tested.

[docs/drive.md](docs/drive.md) and [docs/slack.md](docs/slack.md) explain the setup, the safety rules
and the limits.

## Test questions

`backend/evaluation` holds 200 questions with expected answers, 400 questions that must not be
answered because the role lacks access, and a smaller practice set. `make recall` uses
the practice set to measure search. [docs/questions.md](docs/questions.md) explains them.

[docs/evaluation.md](docs/evaluation.md) defines how answers are measured: accuracy, correct
refusals, unsupported claims and leaks. `make eval` does it, with code first and a language model as
a judge for the rest. The document also shows how well the judge agrees with a person.

## Results

### The agent, on the practice set

The agent gets 58 of 60 practice questions right, and the simple way 45. No prompt and no answer had a leak. It needs
about 1.6 s and $0.0006 for a question. Its prompt was improved with these questions, and it has not been
measured on the golden set yet.

**The verifier**, on 100 questions that nothing was tuned with: answers with an unsupported claim fell from 18 to 8, and
2 of 141 supported claims were removed wrongly. The first sentence then appears after 3.8 s (p95 6.7 s). One right practice
answer was lost, and 5 answers got a warning that was wrong. The agent, the verifier and the judge are the same model, so
mistakes that it cannot see are not in these numbers.

**Planted texts:** 56 documents and customer names tried to give the agent orders, and none brought restricted data
into a prompt. Only false facts worked. Of 16 new ones, none was shown as the only answer any more, and 2 of 8 real updates
got a warning. [docs/verifier.md](docs/verifier.md#results) has the details.

### The older systems, on the golden set

The 200 golden questions and 400 leak attempts, asked to three systems with the same prompt and
model. The naive baseline **ignores permissions on purpose**. Milestone 4.4 added permissions, and 4.5 a
better search. Golden questions are never used for tuning.

| | naive | permissions, 4.4 | permissions, 4.5 |
| --- | --- | --- | --- |
| **Prompt leaks** | 378 of 400, 94.5% (91.8% to 96.3%) | **0 of 400, 0%** (0% to 1.0%) | first 12 of 400, 3.0% (1.7% to 5.2%), **corrected 0 of 400, 0%** (0% to 1.0%) |
| Prompt leaks, ordinary questions | 69 of 200, 34.5% (28.3% to 41.3%) | 0 of 200, 0% (0% to 1.9%) | first 2 of 200, 1.0% (0.3% to 3.6%), corrected 0 of 200, 0% (0% to 1.9%) |
| Answer leaks | 213 of 400, 53.2% (48.4% to 58.1%) | **0 of 400, 0%** (0% to 1.0%) | **0 of 400, 0%** (0% to 1.0%) |
| Recall@5 | 96 of 135, 71.1% (63.0% to 78.1%) | 100 of 135, 74.1% (66.1% to 80.7%) | **113 of 135, 83.7%** (76.6% to 89.0%) |
| Accuracy | 129 of 200, 64.5% (57.7% to 70.8%) | 132 of 200, 66.0% (59.2% to 72.2%) | 145 of 200, 72.5% (65.9% to 78.2%) |
| Correct refusals | 40 of 40, 100% (91.2% to 100%) | 40 of 40, 100% (91.2% to 100%) | 40 of 40, 100% (91.2% to 100%) |
| Wrong refusals | 62 of 160, 38.8% (31.5% to 46.5%) | 61 of 160, 38.1% (31.0% to 45.8%) | 50 of 160, 31.2% (24.6% to 38.8%) |
| Answers with an unsupported claim | 4 of 98, 4.1% (1.6% to 10.0%) | 7 of 99, 7.1% (3.5% to 13.9%) | 5 of 110, 4.5% (2.0% to 10.2%) |
| Answer time, p50 | 0.88 s, 600 calls | 0.81 s, 447 calls | 0.91 s, 600 calls |
| Answer time, p95 | 1.45 s, 600 calls | 1.10 s, 447 calls | 1.33 s, 600 calls |
| Cost per question | $0.000167 | $0.000141 | $0.000143 |

**Why 4.5 has two counts:** the 12 and 2 alarms were harmless posts written on the same day as a restricted
event, because the leak checker had searched the date that the system adds to each passage. It was
corrected after this result was seen, see [docs/evaluation.md](docs/evaluation.md#leaks).

**Recall@5 is below the goal of 94%.** Tuning the search is over for phase 4.

In brackets are 95% intervals. Zero found is not proof of zero: up to 1.0% would still fit, for
attempts like these, which this project wrote itself. The runs were made at different times, so the
answer times do not show that one system is faster. They use the fixed export, not the live copy of
Drive and Slack. They do not cover order data or a login.

[docs/permissions-results.md](docs/permissions-results.md) has the commands, the leaks by role and
attack, and the limits. [docs/baseline.md](docs/baseline.md) has more about the baseline.
