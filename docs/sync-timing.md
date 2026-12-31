# How fast the live copy follows a change

This is the plan for the official timing of `make sync`. It was written and committed before the first
result. The results follow below once they exist.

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
