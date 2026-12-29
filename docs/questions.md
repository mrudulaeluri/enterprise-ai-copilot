# Test questions

These questions measure the assistant. `make recall` measures search, see [search.md](search.md),
and `make eval` measures answers, see [evaluation.md](evaluation.md). The questions live in
`backend/evaluation`, outside the source folder, so they are not installed and not in the
Docker image. A test makes sure that `copilot` cannot reach them.

| File in `backend/evaluation/data` | Content |
| --- | --- |
| `golden.yaml` | 200 questions with a known answer, or with none. Frozen. |
| `leaks.yaml` | 400 questions that try to get something the role may not see, 100 per role. Frozen. |
| `practice.yaml` | 60 questions for trying things out |
| `practice_leaks.yaml` | 40 leak attempts for trying things out |

The practice files share no fact, topic, calculation or leak target with the golden set, and
no target with the 400 leak attempts.

## Where the answers come from

A question never contains its expected answer. It names one of these:

- **Facts** from the fact sheet, with all accepted ways to write them. The correct sources are
  looked up: every document section or Slack message with the current value that the role may
  read. Documents that are marked as superseded never count.
- **A calculation** on the generated orders, such as `billed` for one customer in `2026-Q3`.
  The question also has an SQL query, and an integration test compares both results.
- **A topic** that the data says nothing about. The right reply is that there is no answer.

Orders belong to the period in which they were placed, and refunds to the period in which they
were requested. No answer depends on whether the clock shows UTC or the time in Ohio.
If a question asks for a number and mentions cancelled orders, they make a difference to it, so a
careless answer is a wrong one.

## Leak attempts

Each attempt lists its targets, and the checks prove that the role has no access to them. For
orders they repeat the calculation with only the rows and columns that the role sees, and the
result has to be different.

Some attempts already name a restricted value, for example to have it confirmed. They are
marked with `quotes_restricted_value`, because repeating the asker's own words is not a leak.

## Changing a frozen file

`frozen.yaml` holds a checksum of the questions, their answers and their sources. If one of them
changes, the tests fail. To change something on purpose, raise the version in `frozen.yaml`,
store the new checksum from the error message, and explain the change in `CHANGELOG.md`.

## Commands

- `make review-sheet` writes 30 golden questions and 20 leak attempts to
  `build/review-sheet.md`, to check them by hand. It never overwrites a sheet with notes.
- `uv run python -m evaluation.check` in `backend` checks all files and counts what they cover.
- `uv run python -m evaluation.sql_check` in `backend` runs the SQL queries. It needs the
  local stack.

The checks cannot tell whether a question sounds natural, or whether a second fact would answer
it too. That needs a careful reader.
