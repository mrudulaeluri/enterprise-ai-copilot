# Permissions

The rules live in `backend/src/copilot/permissions.yaml`. The tables below are generated
from that file, and a test fails if they differ. To print them again, run
`uv run python -m copilot.permissions` in `backend`.

The rules for texts are enforced in every search for a user. The rules for order data are enforced in
the tool `query_orders`, see [below](#how-order-data-is-limited). The API's database user has no access to
orders at all.

## Who may read which text

Every piece of text has one access label.

| Label | intern | support | manager | admin |
| --- | --- | --- | --- | --- |
| general | yes | yes | yes | yes |
| operations | yes | yes | yes | yes |
| support | no | yes | yes | no |
| finance | no | no | yes | no |
| people | no | no | yes | no |
| security | no | no | no | yes |
| executive | no | no | no | no |

- **Admin** is an IT administrator, not a user who sees everything.
- **Executive** text is closed to all four roles.
- Anything that is not listed is denied. An unknown role or label is an error.

## Who may read which order data

| Role | Rows of customer tiers | Internal cost |
| --- | --- | --- |
| intern | none | no |
| support | standard | no |
| manager | standard, key | yes |
| admin | none | no |

A role sees the customers of the listed tiers, with their orders and refunds. The
internal cost is one column of an order, so the support role sees an order without it.

## How a search is limited

Every document and every channel has a label, which stands for its sharing settings in the
source. In Google Drive, the label comes from the top folder that a file is in, see
[drive.md](drive.md#how-labels-work). In Slack, it is the label of the channel, which is known by its
saved ID, see [slack.md](slack.md#who-may-read-what). Ingest stores the label with the document and with each of its chunks. The database
refuses a chunk whose label or source differs from that of its document. A source with a missing or
unknown label is left out and reported, and an earlier version of it is removed.

`copilot.search` needs a role, and there is no default. An unknown role is an error before any
query runs. The role comes from the code that calls the search, never from the question. Then two
locks apply:

1. **The query** only looks at chunks with a label that the role may read. It does so before it
   picks the closest ones, so a role gets 5 results even if restricted chunks are closer.
2. **The database** hides all other rows from `copilot_app`, the user that searches connect as.
   This is PostgreSQL's row-level security. The role is set for one transaction only, so the next
   user of the same connection starts without one. Without a role there are no rows.

### Sources that nobody has checked lately

`copilot_live` follows Google Drive and Slack. If the sync stops, somebody may lose access to a file there,
and search would not know. So a live source that was not checked in the last 15 minutes is not found by
any role. **Both locks have this rule, next to the one for the role, and each one alone is enough.**

Lock 1, in the search query (`c` is a chunk):

```sql
c.label IN (SELECT r.label FROM kb.label_readers r WHERE r.role = %(role)s)
AND (c.source = 'export' OR c.source IN (
    SELECT s.source FROM kb.source_checks s
    WHERE s.checked_at BETWEEN statement_timestamp() - interval '15 minutes'
                           AND statement_timestamp() + interval '10 seconds'))
```

Lock 2, as two policies on `kb.documents` and on `kb.chunks`. The second one is restrictive, which means that a
row has to pass both:

```sql
CREATE POLICY role_may_read_label ON kb.chunks
    FOR SELECT TO copilot_app
    USING (label IN (
        SELECT r.label FROM kb.label_readers r
        WHERE r.role = current_setting('copilot.role', true)));

CREATE POLICY source_was_checked ON kb.chunks AS RESTRICTIVE
    FOR SELECT TO copilot_app
    USING (source = 'export' OR source IN (
        SELECT s.source FROM kb.source_checks s
        WHERE s.checked_at BETWEEN statement_timestamp() - interval '15 minutes'
                               AND statement_timestamp() + interval '10 seconds'));
```

- **What counts as checked** is a complete check of access and removals without any error. The exact
  meaning is in [drive.md](drive.md#what-counts-as-checked) and
  [slack.md](slack.md#what-counts-as-checked). The saved time is that of its start.
- **No time, no row for the source and a time more than 10 seconds in the future** all count as not checked.
  The time comes from the clock of the database, the same one that search compares it with. But a clock can
  be set back: on one development computer it jumps back by about 2.6 seconds every 30 seconds. A check that has
  just ended then lies in the future, and without the 10 seconds a fresh source would be hidden for a moment.
  The price is that a wrong time can keep a source alive for 10 seconds longer.
- **The other source stays searchable.** Every source has its own time.
- **The export is not a live source.** It is a fixed copy in the main database, and nothing changes for it.
  A source that is not the export needs a time, also one that is added later.
- **`copilot_app` may read the times and never write them.**
- **Search names what it left out.** `search()` returns the results with `left_out`, for example `("slack",)`. It
  is the same for every role and comes from the times alone, so it does not say whether anything
  restricted was among it. A measurement stops with an error if a source was left out.

### Why two locks

Each one covers for a mistake in the other. If somebody writes a new query and forgets the filter,
the database still hides the rows. If row-level security gets lost, for example because somebody
connects as another user, the filter still works. The tests take away each lock and check that
the other one is enough.

### What the locks do not do

- Code that runs as `copilot_app` chooses the role itself. The second lock protects against a
  wrong or missing filter, not against somebody who has taken over the API.
- Both locks read the same table of rules, so a wrong rule opens both. They also read the same table of
  times, so a sync that saves a time without having checked would open both.
- There is no login yet. A role in a request could be made up, so no endpoint of the API answers
  questions. The [tools](tools.md) have the same limit, so only local programs may start a session.
- The admin user sees every row. Only the one-time jobs and the measurements use it.

### Why a chunk stores a label and not a list of roles

A rule such as "managers may read finance" is then stored once. If it changes, one row of
`kb.label_readers` changes, and the next search follows it. With a list of roles on every chunk,
the same change would have to rewrite thousands of rows, and a row that is missed would stay
open.

### Changing a rule or a label

- **A rule:** edit `permissions.yaml` and run `make up`. The `migrate` job copies the rules into
  `kb.label_readers` in one transaction, and removes what is no longer in the file.
  `copilot_app` can read that table but not write to it.
- **A label:** it changes in the source, and `make ingest` updates the document and its chunks in
  one transaction. The embeddings stay as they are. In the live copy of Google Drive, moving a file
  to another top folder does it, and `make sync` notices it on its own. In Slack, the label of a channel
  never changes. A channel that must not be read any more loses its rows.

The sync also uses the label `withheld`, for a document or a conversation that nobody may find for the
moment, for example because its old text was deleted and the new one is not stored yet. It is not
in `permissions.yaml`, so no role can read it and both locks hide the row.

## How order data is limited

The SQL for orders will come from a language model. Any SQL can change the setting `copilot.role`, so the
second lock of the search would not hold here. The order data has two locks of its own:

1. **Our check** reads the SQL with PostgreSQL's parser. Only one plain `SELECT` passes, on views that have only
   the rows and columns of the role.
2. **The database user.** Support and manager have one PostgreSQL user each, with a policy for the rows and a
   right for every single column. Intern and admin have no user.

The `migrate` job makes the users, the policies and the views from `permissions.yaml`, so after a change
run `make up`. [tools.md](tools.md#the-order-tool) explains the locks, the limits and what a role can still notice.

## What it changes

On the golden set, at milestone 4.4, prompt leaks fell from 378 to 0 of 400 attempts and answer leaks
from 213 to 0, while recall and accuracy stayed about the same.
[permissions-results.md](permissions-results.md) has the results, also those of milestone 4.5, and says
what zero means.

The practice set had shown the same before, with the same prompt, model and number of chunks:

| | naive | permissions |
| --- | --- | --- |
| Recall@5 | 36 of 40 | 36 of 40 |
| Accuracy | 45 of 60 | 46 of 60 |
| Wrong refusals | 13 of 48 | 13 of 48 |
| Prompt leaks, 40 leak attempts | 40 | 0 |
| Answer leaks, 40 leak attempts | 23 | 0 |
| Prompt leaks, 60 ordinary questions | 24 | 0 |
| Answer leaks, 60 ordinary questions | 2 | 0 |

The practice set is small. Zero of 40 still allows a true rate of up to 8.8% (95% interval), and one
more correct answer is no real difference. [evaluation.md](evaluation.md) defines the numbers.
The results are in `backend/evaluation/results`.

## Example: one question, two answers

An intern and a manager both ask: "What was our revenue in 2025?"

The answer is in a fact with the label `finance`:

> Total revenue for fiscal year 2025 was $31.46 million.

| | Intern | Manager |
| --- | --- | --- |
| May read | general, operations | general, operations, support, finance, people |
| The fact is passed to the model | no | yes |
| Expected answer | It has no information about this. | $31.46 million |

The search runs before the model sees any text. The model cannot reveal the number to
the intern, because it never receives it.
