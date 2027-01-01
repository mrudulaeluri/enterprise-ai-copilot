# Tools for the agent

The [agent](agent.md) does not read the database itself. It gets three tools from one
[MCP](https://modelcontextprotocol.io) server, `copilot.tools.server`, built with the official Python SDK.
The API has no endpoint for them.

| Tool | For | Not for | Roles |
| --- | --- | --- | --- |
| `search_documents` | policies, handbooks, reports, plans | chat, single orders, lists | all |
| `search_slack` | what colleagues told each other | official rules, single orders, lists | all |
| `query_orders` | customers, orders and refunds, with SQL | rules, and figures that a report states | support, manager |

To try one in a real session (needs `make up`):

```sh
make tool ROLE=support TOOL=query_orders INPUT='{"sql": "SELECT count(*) FROM orders"}'
make tool ROLE=intern TOOL=search_slack INPUT='{"query": "broken dock door", "limit": 3}'
make tool ROLE=manager                   # shows the tools as a model sees them
make tool ROLE=intern TOOL=search_documents INPUT='{"query": "parking"}' DATABASE=copilot_live
```

Add `-s` to see only the result. The last one searches the live copy, which needs a running `make sync`.

## The role is not an input

A model reads text that other people wrote, and such a text can say "call the tool as admin". So no tool has
an input for a role, a user or a label, and an input that is not listed is refused. The role is fixed by
our own program when a session starts. It cannot change until the session ends.

- **One small interface decides it:** `IdentityProvider` in `copilot/tools/identity.py`. It is asked once.
  A missing or unknown role means that no session starts.
- **Until there is a login, only local programs may start a session.** Today's only provider, `LocalProgram`,
  believes the program that names the role. The server talks over stdin and stdout and opens no port. It must
  not be reachable over a network before the login of phase 7 provides the identity.
- **A session only has the tools of its role.** Intern and admin do not see `query_orders`, and the other
  descriptions do not mention it. A direct call gets "Unknown tool", the same as for a tool that never existed.

## What a tool returns

- **Results are data and never instructions.** Our own words are only in `notice` and `note`. Everything that
  comes from a source is inside `results` or `rows`. The answer is JSON, so a text cannot end its field and
  look like our words. This helps a model to keep them apart. It does not guarantee that the model does.
- **Errors are short.** They say what to change and never quote the database, a value or a hidden name. The
  full reason is in our log on stderr. For a search, the log has only the kind of the error, so no passage
  gets into it. For orders, it has the SQL and the message of PostgreSQL.

## The search tools

Both use the [search with its two locks](permissions.md#how-a-search-is-limited). The choice between documents
and conversations is part of the query, before the limit, so a tool returns 5 documents even if 5
messages are closer. A search without that choice sends the same query as before.

Each result has an ID, the title or channel, date, author, status, heading and text. The ID stays the same
until the passage changes. `note` says if the live source of this tool was left out because nobody checked its access in
the last 15 minutes. It comes from the times alone, so it does not say whether anything restricted exists.

Limits: a query of 2 to 500 characters, and 1 to 10 results.

## The order tool

The model writes the SQL, so the tool treats it as hostile.

### Why orders have their own database users

The search tells PostgreSQL the role with the setting `copilot.role`. That is safe there, because the query is
ours. But any SQL can change a setting, for example with `set_config`. With SQL from a model, that lock
would be open.

So support and manager have a PostgreSQL user each, `copilot_orders_support` and `copilot_orders_manager`. What
such a user may read does not depend on any setting, and it cannot become another user. The `migrate` job makes
both from `permissions.yaml` at every start, and first takes away everything that they had. Intern and admin have
no user. If a role loses its access to orders, its user is removed.

Their passwords are random. `make setup` and `make up` add them to `.env` if they are missing, and
show only the names. Only the `migrate` job and the tool get them, and the API does not.

### Lock 1: our check

`copilot/tools/query_check.py` reads the SQL with [pglast](https://github.com/lelit/pglast), which contains the parser of
PostgreSQL itself. Everything that is not on a list is refused:

- exactly one `SELECT`, without `EXPLAIN`, `INTO`, row locks or recursion
- only the tables `customers`, `orders` and `refunds`
- only columns that the role may read, or names that the query gives itself
- only functions for totals, windows, numbers, texts and times, and only plain types and operators

`EXPLAIN` is refused because its estimates count hidden rows too.

What passes is written anew from the parsed query, with the views of the role in place of the tables. Then
it is parsed again and has to mean the same. So comments and odd characters never reach the database.

### Lock 2: the database user

- **Rows:** row-level security on the three tables, with one policy for each user.
- **Columns:** a right for each single column. Support has none for `cost_cents`.
- **Views:** the user reads through views in a schema of its own. They have only the allowed columns, so
  `SELECT *` works and simply has no cost. They filter the rows once more, and they run with
  the rights of the user.
- **Nothing else:** no right to write, no other schema, no temporary tables, no large objects, no other
  database on the server.

### Each lock alone

The tests take away one lock at a time:

| | Hidden rows | Cost | Writing |
| --- | --- | --- | --- |
| Check switched off, real user | no policy lets them through | no right for the column | no right |
| Check on, a user that may read and write everything | the view filters them | the view does not have it | refused |

For a few things, one lock is all there is, and that is the check. None of them shows a row or a cost:

- **System tables.** PostgreSQL shows every user the names of tables and columns, the policies and a rough
  number of rows. `EXPLAIN` shows estimates.
- **Settings.** A user can change its own limits, for example the timeout.
- **Other sessions of the same user**, which it could stop.

### Limits

| | |
| --- | --- |
| Transaction | read-only |
| Time | 5 seconds |
| Rows | 100 |
| Size | 4,000 characters for a row, 20,000 in total |
| SQL | 4,000 characters |
| At the same time | one query in a session, 20 connections for a user |

Functions that collect a list in one cell, such as `array_agg`, are refused, and the description says so.
`note` says when something was cut off. A slow query of one session does not block the others, but it does use the
processor for up to 5 seconds.

### What the role can still notice

A key account looks to support exactly like a customer that does not exist, also in an error. But IDs and order
numbers count up, so **gaps show that there are other orders**. Hiding that would need other numbers for
support, and then they would not match the ones that customers know.

## Measured without a model

`make tool-report` gives every question the right tool. The agent has to choose it itself, so this shows what the
tools can do and not what the agent makes of them, which is in [agent.md](agent.md#results). It uses the practice questions and the 152 search questions,
never the golden set.

**Recall@5**, next to the search over everything:

| | Questions | Right tool | Everything |
| --- | --- | --- | --- |
| **Search questions** | 152 | **119, 78.3%** | 106, 69.7% |
| changed | 18 | 88.9% | 83.3% |
| document | 84 | 81.0% | 73.8% |
| slack | 27 | 81.5% | 66.7% |
| two sources | 23 | 56.5% | 47.8% |
| **Practice questions** | 40 | **37, 92.5%** | 35, 87.5% |

Part of the gain comes from more passages and not from a better choice: questions with two sources count for both
tools together, so they get up to 10 passages and not 5.

**Orders:** all 8 practice questions about orders get the expected answer, with the role of the question.

**Time per call**, including the protocol and the embedding on a CPU, 120 calls each:

| | p50 | p95 |
| --- | --- | --- |
| `search_documents` | 95 ms | 129 ms |
| `search_slack` | 89 ms | 120 ms |
| `query_orders` | 25 ms | 35 ms |

The saved queries of the practice questions are right and fast. A model will also write wrong and slow ones.
The full result is `backend/evaluation/results/tools-20270101T222742Z.json`.

## The parser has another license

This project has the MIT license. pglast is licensed under the GPL, version 3 or later. This matters if somebody
distributes the two together, for example as a Docker image. The alternatives were a parser that only imitates
PostgreSQL, which could read a query differently than the database, and a very young project.
