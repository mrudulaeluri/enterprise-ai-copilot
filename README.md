# Enterprise AI Copilot

Status: in progress

A permission-aware assistant for Larkfield Logistics, a fictional company. It
will answer questions from Google Drive, Slack and PostgreSQL, and will filter
content by the asker's role before any text reaches the model.

None of that is built yet. The repository currently contains a typed settings
module and the project's quality checks.

## Getting started

You need git, make and [uv](https://docs.astral.sh/uv/). uv downloads Python
3.12 if it is missing.

```sh
make setup   # install dependencies and git hooks
make check   # run lint, format check, type check and tests
```

The defaults work without any configuration. To change them, copy
`.env.example` to `.env` and edit it.
