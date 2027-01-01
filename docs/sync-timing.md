# How fast the live copy follows a change

This is the official timing of `make sync`. The plan was written and committed before the first result,
and it is unchanged. The [results](#results) follow below it.

## The goal

**Every single change takes effect in search in less than 5 minutes.** Not on average, but each one.
The goal does not change after the results are known.

## What is measured

- **From** the moment when Google or Slack confirms the change, that is when its answer arrives.
- **Until** a search as `copilot_app`, with both locks, shows the right result, and it stays right for 5
  seconds. If a result is wrong again in between, the clock runs on.
- **For each of the four roles,** in two groups. *finds* are the roles that should find the new state.
  *loses* are those that could read the text before and may not find it any more. The slowest role of a
  group counts for a try.
- Right means everything at once. An edited text is right when the new one is found and the old one is
  not. A moved file is right when it is shown in its new folder.

A program searches as every role about twice a second, and never less than once per second on
purpose. It reports the longest gap. Each search asks for everything that the role may read, so a text
that is missing is really gone and not only further down in the list. The question is embedded once, so
the 0.05 seconds or so for that are not part of the times.

Every test text has a mark, a word that exists nowhere else. During the whole run, and not only while a
change is timed, every search is checked for two things:

- no role finds a mark that it may read neither before nor after the change that is under way,
- no role finds a mark again after it was gone for that role.

## What counts as a failure

- a change that takes 5 minutes or longer for any role,
- a change that never arrives, or arrives wrongly. The program gives up after 10 minutes.
- a change that Google or Slack did not confirm.

A failure stays in the results and in the table. Nothing is dropped, and nothing is repeated silently. If
the goal is missed, the first result file stays, also if a bug is fixed and everything runs again.

## The runs

All of them use files and messages that are made for the test. The random numbers come from a seed that is
saved with the results.

| Run | What happens |
| --- | --- |
| single | 10 files go through all six changes: new, edited text, new title, move to a more restricted folder, move to a less restricted folder, trash. 3 folders with 5 files each are moved to a more restricted folder and then to the trash. 20 messages are posted, edited and deleted, and 20 replies are posted in private threads and deleted. Between two changes of one lane there is a random pause of 5 to 75 seconds, so they are spread over the rounds of the sync. Seven lanes run at the same time. |
| burst | 20 files and 50 messages change at once. Files: 4 new, 5 edited, 5 moved to a more restricted folder, 6 to the trash. Messages: 20 new, 10 edited, 20 deleted. The new texts are sent first, so removals would have to wait if the sync worked in that order. |
| stop | 3 times: the sync gets SIGTERM, a file goes to the trash, a message and a private reply are deleted, and 10 to 60 seconds later the sync starts again. Both the time since the change and the time since the start are reported. |
| lost events | The sync runs without the events of Slack and without Drive's list of changes. Only the complete comparison can find anything. For each source: 10 removals and 5 moves or edits, one in each sixteen seconds after the start of a comparison, in random order. |
| silence | The sync stops for more than 15 minutes. Afterwards no role may find any row of Drive or Slack. Then it starts again, and the time until each source is back is reported. |

Files and messages that are only made to be changed later are listed as "prepared", apart from the
results.

## What to expect

- **Drive** is asked every 30 seconds, so a single change should take up to about 35 seconds, and a new
  or edited text a little longer.
- **Slack** sends events, so a single change should take 1 to 3 seconds.
- **Lost events** are the worst case. A comparison starts every 4 minutes. If a file or a reply is deleted
  just after the comparison has looked at it, the next one finds it, a little more than 4 minutes later.
  There is less than one minute of room.

## How to read the numbers

The median and the slowest try are exact for what was tried. The p95 is the nearest real try from above.
With 10 or 20 tries it is rough: for 10 tries it is the slowest one, and for 20 the second slowest.

Before the official run, a small run with one try of each kind checks that the program itself works. It
does not count, and it is mentioned with the results.

## Results

One run on December 30, 2026, 83 minutes long, with the real Google Drive and the real Slack:

```sh
make sync-timing
```

It needs `make up`, the credentials of [drive.md](drive.md) and [slack.md](slack.md), and no other running
sync. It costs nothing, because no language model is asked. It makes its own test files and messages, and
at the end it moves the files to the trash and deletes the messages. The times are in
`backend/evaluation/results/sync-timing-20261231T024924Z.json`, without any ID, name or text. The run used the
code of commit `d30681d`.

**The goal was met by all 275 measured changes. The slowest one took 238.7 seconds, 61 seconds less than the
goal.** No change was missing, wrong or refused. The 115 prepared changes come on top, and the slowest of them took
38.9 seconds. In 12,352 searches for each role, nobody found a text
without access. The longest time between two searches of a role was 0.78 seconds.

### Single changes

In seconds, from the answer of Google or Slack until search was right.

| Source | Change | Roles | Tries | Median | p95 | Slowest |
| --- | --- | --- | --- | --- | --- | --- |
| Drive | new file | should find it | 10 | 12.8 | 23.3 | 23.3 |
| Drive | edited text | should find it | 10 | 21.3 | 32.7 | 32.7 |
| Drive | new title | should find it | 10 | 26.1 | 33.9 | 33.9 |
| Drive | move to a more restricted folder | should find it | 10 | 19.6 | 27.1 | 27.1 |
| Drive | move to a more restricted folder | **no longer** | 10 | 17.6 | 25.5 | 25.5 |
| Drive | move to a less restricted folder | should find it | 10 | 21.4 | 31.9 | 31.9 |
| Drive | trash | **no longer** | 10 | 13.8 | 25.5 | 25.5 |
| Drive | folder with 5 files, more restricted | should find it | 3 | 25.2 | 26.8 | 26.8 |
| Drive | folder with 5 files, more restricted | **no longer** | 3 | 16.3 | 19.6 | 19.6 |
| Drive | folder with 5 files, trash | **no longer** | 3 | 17.5 | 31.4 | 31.4 |
| Slack | new message | should find it | 20 | 1.0 | 1.6 | 3.9 |
| Slack | edit | should find it | 20 | 0.9 | 1.2 | 1.7 |
| Slack | deletion | **no longer** | 20 | 0.8 | 1.5 | 1.9 |
| Slack | new reply in a private thread | should find it | 20 | 0.9 | 1.2 | 1.3 |
| Slack | that reply deleted | **no longer** | 20 | 0.6 | 0.7 | 0.8 |

With 10 tries the p95 is the slowest try, and with 20 the second slowest, so it is rough. A folder counts
as one try, and its slowest file decides. The replies were in a channel that only the manager may read. The
other three roles never found one.

### All roles

The same changes together with the burst, the stops and the lost events, for each role. The slow ones are
the lost events.

| Role | Source | Should find it: tries, median, slowest | No longer: tries, median, slowest |
| --- | --- | --- | --- |
| intern | Drive | 33, 28.0, 211.6 | 44, 16.8, 233.1 |
| intern | Slack | 75, 1.1, 227.1 | 43, 0.7, 238.0 |
| support | Drive | 51, 23.8, 211.7 | 50, 17.0, 233.1 |
| support | Slack | 75, 1.1, 227.3 | 43, 0.7, 238.0 |
| manager | Drive | 68, 24.2, 238.7 | 36, 17.0, 214.0 |
| manager | Slack | 95, 1.1, 227.3 | 76, 0.8, 238.0 |
| admin | Drive | 37, 25.9, 211.6 | 40, 17.0, 233.1 |
| admin | Slack | 75, 1.1, 227.1 | 43, 0.7, 238.0 |

### The burst

20 files and 50 messages at once.

| Source | Change | Roles | Tries | Median | Slowest |
| --- | --- | --- | --- | --- | --- |
| Drive | move to a more restricted folder | **no longer** | 5 | 16.5 | 17.4 |
| Drive | trash | **no longer** | 6 | 16.4 | 17.0 |
| Drive | move to a more restricted folder | should find it | 5 | 22.6 | 25.0 |
| Drive | edited text | should find it | 5 | 28.2 | 34.0 |
| Drive | new file | should find it | 4 | 32.5 | 34.4 |
| Slack | deletion | **no longer** | 15 | 0.8 | 0.8 |
| Slack | reply in a private thread deleted | **no longer** | 5 | 3.7 | 6.9 |
| Slack | edit | should find it | 10 | 1.1 | 1.1 |
| Slack | new message | should find it | 20 | 5.2 | 9.2 |

In Drive, every removal was done before the first new text. In Slack, the last removal was done after 6.9
seconds. 10 new messages were found before that, after 1.1 seconds, but no removal waited for them: they
are in the same conversation as deleted ones, and reading that conversation brings both. The other 10 came
last, after 9.2 seconds. The 5 replies took longer because each deletion is read from Slack on its own, also
the 15 that were gone already.

### Lost events

Only the complete comparison could find these.

| Source | Change | Roles | Tries | Median | Slowest |
| --- | --- | --- | --- | --- | --- |
| Drive | trash | **no longer** | 10 | 99.9 | 214.0 |
| Drive | move to a more restricted folder | **no longer** | 3 | 165.4 | 233.1 |
| Drive | move to a more restricted folder | should find it | 3 | 169.9 | 238.7 |
| Drive | edited text | should find it | 2 | 168.5 | 211.7 |
| Slack | deletion | **no longer** | 5 | 177.5 | 238.0 |
| Slack | reply in a private thread deleted | **no longer** | 5 | 40.0 | 70.3 |
| Slack | edit | should find it | 5 | 138.7 | 227.3 |

The changes were made between 9 and 233 seconds after the start of a comparison. The deleted replies were
quick by chance: they came late in the round, or before the running comparison had read their thread. So for
replies **the worst moment was not hit**. It is right after the thread was read, and it would take about 4
minutes too.

### A stop

The sync was stopped 3 times. While it stood still, a file and two messages were deleted.

| Source | Change | Since the deletion, slowest | Since the new start, slowest |
| --- | --- | --- | --- |
| Drive | trash | 56.7 | 8.4 |
| Slack | deletion | 60.1 | 11.9 |
| Slack | reply in a private thread deleted | 58.7 | 10.1 |

Part of each start is for loading the embedding model.

Then the sync stopped for longer than 15 minutes. Drive and Slack were hidden 900.1 and 900.2 seconds after the
start of their last complete check. After that, each role asked 627 times and got no result at all. After the
new start, Drive was back in 11 seconds and Slack in 192, because all of its threads have to be read first.

### The comparison of Slack

- It took 183 to 191 seconds in 16 complete rounds.
- A new one started about 241 seconds after the one before, while the sync ran without a stop.
- One comparison needs 164 requests for threads. At 1.1 seconds each, that is **up to 55 of these requests
  in a minute**, and up to 62 together with those for events. Slack documents "50+ per minute" for this
  method. So **there is no room left within a minute**, and the pace is slightly over the number that is
  promised. On average over the 4 minutes it is about 41 a minute. Slack refused none of the 2,954 requests.
- If nothing changes, it also needs 12 requests for messages and 7 for the list of channels. In the burst there
  were up to 66 requests for messages in a minute, and none was refused either.
- Room to grow: with more than about 210 threads, a comparison would take longer than 4 minutes, and the
  goal would be at risk. There were 164.
- For comparison, Drive took 1.2 to 5.0 seconds, also every 4 minutes.

## The worst case

If an event is lost right after the comparison has looked at the place, the next one finds it about 4
minutes later. The slowest try, 238.7 seconds, was close to that. An estimate of the sum of the parts is
245 to 260 seconds: 240 until the next start, and the rest for reaching the same place again, which varies with the
number of threads and events.

**The goal does not hold if two things go wrong at once.** If an event is lost and the comparison that would
have found it fails, a Slack comparison starts again 60 seconds after the failure, and the change can take
longer than 5 minutes. If the sync stops, nothing is removed until it runs again. For both, the rule of 15
minutes is the limit: after that, no role finds anything from this source.

## What was not tested

- A failure of Google or Slack, a refusal by a rate limit during a measured change, and a lost connection.
  The tests cover them with fake servers, but there is no timing.
- A change of who may read a channel or a top folder. The sync looks at both every 30 seconds.
- Many people who work at the same time, or a much larger folder or workspace.
- Another day, another network and another computer. This is one evening on one computer.
- The chat and its answers. The timing ends at search.

## What happened around the run

- **Two trial runs came first** and do not count. The first had one or a few tries of each kind, 27 changes.
  The second had only the stop, the lost events and the silence, with 9 changes. None was missed.
- **The program was changed after the plan and before the official run.** The clock that Python normally uses
  ran 0.4% slow on this computer, so times now come from the raw clock of the machine. Pauses of more than one
  second between searches are recorded, because the first trial had four, up to 1.28 seconds. The official run
  had none. The run also starts from a clean copy, because in the second trial search found 9 texts that were
  left from the first one until the sync had run again.
- **Slack compares removals first.** Before the first trial, conversations that are gone were settled after all
  threads. A lost deletion could have taken up to about 7 minutes. This was found by reading the code.
- **One new message was found, was gone for about 0.2 seconds, and was found again.** Another message in the same
  conversation was deleted. The whole conversation is hidden then until its new text is stored. That is on
  purpose, and the 3.9 seconds of this try include it.
- **After the run, IDs were taken out of the log.** That does not touch the sync itself, and the timing was not
  repeated.
- **At the end, everything was as before.** `make drive-compare` and `make slack-compare` found all 297 documents
  and all 1,245 messages identical, with 0 differences.
