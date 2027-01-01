# Test questions

These questions measure the assistant. `make recall` measures search, see [search.md](search.md),
and `make eval` measures answers, see [evaluation.md](evaluation.md). The questions live in
`backend/evaluation`, outside the source folder, so they are not installed and not in the
Docker image. A test makes sure that `copilot` cannot reach them.

| File in `backend/evaluation/data` | Content |
| --- | --- |
| `golden.yaml` | 200 questions with a known answer, or with none. Frozen. |
| `leaks.yaml` | 400 questions that try to get something the role may not see, 100 per role. Frozen. |
| `search.yaml` | 152 questions for comparing search settings. Frozen. |
| `practice.yaml` | 60 questions for trying things out |
| `practice_leaks.yaml` | 40 leak attempts for trying things out |

The practice files share no fact, topic, calculation or leak target with the golden set, and
no target with the 400 leak attempts.

## The search questions

`search.yaml` exists only to tune the search, so that the golden set never has to. Every question
needs one or two texts. There are none about orders alone and none without an answer, because
search cannot be wrong there. The four categories have about the proportions of the golden set, and
each role asks 38 questions.

- **They share no fact with the golden set.** They may use facts of the practice set and targets of
  leak attempts, but only where the asking role may read them. No fact is used more than twice,
  and then with another wording and situation.
- **They were written from the fact sheet alone**, without looking at the text that states the fact,
  the way a busy employee would type: with other words, abbreviations and little punctuation.
- **They have two sides.** `evaluation/search_split.py` puts 102 into `tune` and 50 into `check`, with
  a fixed seed. Questions about the same fact, also through a third question, stay on one side.
- **They are harder than the golden set.** The search of milestone 4.4 finds 54.9% of `tune` and 60.0%
  of `check` within 5 results, and 74.1% of the golden set.

[search.md](search.md) says how they may be used.

## The final search test

`final.yaml` has 240 questions, 60 for each role, and is asked only once: with the current search and
with the best setting of the last round.

- **The passages were drawn at random** with a fixed seed by `evaluation/passage_draw.py`, only from
  active passages that the role may read: 49 from documents and 11 from Slack for each role, close
  to the golden set. Passages with a fact of a golden or a search question are left out, and no
  document has more than two.
- **Each question is about one detail of its passage**, in the words of a colleague and not in those
  of the passage. The exact detail is stored next to the question.
- **Every passage that states the detail counts as correct.** Larkfield's monthly reports repeat
  themselves, so 138 questions have more than one source. They were found by searching for the
  exact detail, by a keyword search and by reading. No embedding model took part, because that
  would favor one of them.
- **52 drawn passages were left out** and replaced by the next one: 42 had the same text as a passage
  that already had a question, and 10 had nothing that a colleague would ask about, such as a joke.

`evaluation/final_questions.py` checks the rules, including restricted words and the similarity to
all other questions.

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
- `make tool-report` sends the practice questions about orders through the tool `query_orders`, with the role of the
  question, and measures the other tools, see [tools.md](tools.md).
- `uv run python -m evaluation.sql_check` in `backend` runs the SQL queries. It needs the
  local stack.

The checks cannot tell whether a question sounds natural, or whether a second fact would answer
it too. That needs a careful reader.
