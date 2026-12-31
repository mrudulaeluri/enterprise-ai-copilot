# Slack

Larkfield's 12 channels with 1,245 messages can also live in a real Slack workspace. The same sync
that follows [Google Drive](drive.md) copies them into `copilot_live`. The measurements keep using
the fixed export in the main database, so a message in Slack can never change a test result.

## Setup

1. Create a Slack workspace with the name "Larkfield Logistics". The free plan is enough.
2. Create two apps in it, the seeder and the reader, with the scopes below. Switch on Socket Mode
   for the reader, and create an app token with `connections:write` for it.
3. Subscribe the reader to the bot events `message.channels` and `message.groups`. Events about
   channels, for example `channel_archive`, only make the sync look a little sooner.
4. Install both apps, and save three tokens as `~/.config/larkfield/slack.json` with the fields
   `seeder_bot_token`, `reader_bot_token` and `reader_app_token`. Only you should be able to read
   the file: `chmod 600`.
5. Run these commands:

```sh
make slack-seed     # create the channels and post what is missing, about 28 minutes
make slack-compare  # compare every conversation with the original, chunk by chunk
make up             # start the database
make sync           # keep copilot_live up to date with Drive and Slack, until Ctrl+C
```

Everything secret stays in `~/.config/larkfield`, outside of the repository. That is also the place
of `slack-channels.json`, which has the ID and the label of each channel. The programs never log a
token, the address of the socket, an ID, a name or a text. Instead of an ID the log has a short code, see
[drive.md](drive.md#finding-a-file-from-the-log). The secret scan finds every kind of Slack token
and that address.

## Two apps

| | seeder | reader |
| --- | --- | --- |
| May | create channels, join and invite, post under any name | read messages, channels and user names |
| Scopes | `channels:manage`, `channels:join`, `groups:write`, `chat:write`, `chat:write.customize`, and to find its own messages again `channels:read`, `channels:history`, `groups:read`, `groups:history`, `metadata.message:read` | `channels:read`, `channels:history`, `groups:read`, `groups:history`, `metadata.message:read`, `users:read` |
| Used by | `make slack-seed` | `make sync`, `make slack-compare` |

The program that runs all the time cannot write anything into Slack. Its token would not let anybody
post in the name of an employee.

## Filling the workspace

Before it writes anything, `make slack-seed` checks that both apps are in the same workspace, and that it
has the right name. Then it creates the channels, public or private as in our data, and adds the
reader. If a public channel with the right name exists already, it is only used if no person has written
a message in it. Otherwise the program stops.

It posts about one message per second, in the order of the originals, without previews. Slack sets
its own time. So the original time, the author and our ID of the message are in its metadata,
where Slack does not show them. The label of the channel and the recorded facts are nowhere in Slack.

A second run finds each message by our ID and posts only what is missing. If a request ends without
a clear answer, the program first looks whether the message is there. It never changes or deletes
anything.

## Who may read what

The label of a message is the label of its channel, and a reply always has that of its thread. The
channel is known by its saved ID. Its name and its topic change nothing.

These are not searchable, and the sync reports each channel once:

- a channel that is not in the list, also if it has a name of ours,
- a direct message,
- a channel that is shared with another organization, or about to be,
- a channel that was public in our data and is private now,
- a channel that the reader is not a member of.

If a private channel becomes public, it keeps its restricted label. The people who wrote in it did so
in private.

**Only the own text of a message counts.** Previews, forwarded messages, attachments, blocks and files
are not even read. They can carry a text out of a private channel into a public one, where it
would get the public label.

The time and the author in the metadata count only for messages of our seeder. Anybody else could
make them up. For all other messages the time and the user of Slack count. An app can write any name
on its messages, so for an app its own name counts.

Slack changes texts a little: it marks up links and names and escapes three characters.
`copilot/slack/messages.py` undoes this and nothing else. If the label of a link hides
another address, both are kept.

## What the sync does

`make sync` follows Drive and Slack at the same time, each with its own connection to the database. If one
of them fails for good, the other goes on, the log says so again every 5 minutes, and the program ends
with an error in the end. Ctrl+C and SIGTERM both stop it between two steps.

Slack sends events through a WebSocket that the reader opens (Socket Mode), so nothing has to be
reachable from the internet. For Slack, the sync does this:

1. **Access first.** Every 30 seconds, and after each event about a channel, it settles the labels of
   all channels. If a channel is closed, its rows are removed before any text is read.
2. **An event is only a hint.** It is acknowledged at once. Then the message, its thread or its day
   is read from Slack again, and only that is stored. So an event may come twice, late or in the
   wrong order.
3. **Everything is compared** at the start, after every new connection and every 4 minutes, counted
   from start to start, because events can be missed. Threads need one request each, and Slack allows
   about 50 a minute. So this takes about 3 minutes. Events are followed in the meantime, also while a
   rate limit has to be waited out.
4. **What takes a text away goes first.** In a comparison, conversations that are gone are settled before
   the threads are read. Among events, deletions come first, then edits, then new messages. If many
   messages belong to one conversation, reading it once is enough for all of them.

What keeps it safe:

- **Hidden first.** If a text was edited or deleted, the old version gets the label `withheld`, which no
  role may read, before the new one is stored. That also happens if the change cannot be read
  because of an error or a rate limit.
- **An error is not a deleted message.** A list with a missing page is an error, and nothing is
  removed. A complete list never decides alone either: whatever it leaves out is read directly
  first.
- **If the reader suddenly sees nothing,** no channel, no message, or if its token is refused, all rows of
  Slack get the label `withheld` and the sync of Slack stops with an error. The next start with
  access gives the labels back.
- **The time is saved last.** `sync.comparisons` has the time for each source when everything was last
  compared. A comparison that fails does not count.
- **Every row knows its source.** Neither sync touches rows of the other one.

### What counts as checked

Search leaves Slack out if its access was not checked in the last 15 minutes, see
[permissions.md](permissions.md#sources-that-nobody-has-checked-lately). For Slack, a check counts only if one
complete comparison ended without any error. That means:

- the labels of all channels were settled, and the rows of closed channels are gone,
- the messages of every open channel were read, every page of them, and **every single thread**,
- every deletion and every edit that this showed is stored.

Following events does not count, because one can be missed, and neither does the look at the channels every 30
seconds. The time that counts is the start of the comparison. So the saved time is normally 3 to 7 minutes
old, and one failed comparison does not hide Slack. After a longer stop, Slack comes back when the first
comparison has ended.

`sync.events` records each change with the same three times as for Drive: when it happened, when it was
noticed and when it took effect. A change that only a comparison finds has no first time.

A thread is one row of the index, and so is one day of a channel outside of threads. If the first
message of a thread is deleted, its replies stay one thread with the same label.

## What the real Slack does

The documentation leaves some things open. This was seen on December 30, 2026, with test messages
that were removed afterwards. The fake Slack of the tests does the same.

- **A deleted first message that has replies is reported as a change,** not as a deletion. Its place stays
  with the subtype `tombstone`. When the last reply goes too, the place is deleted, with an event
  of its own.
- **A deleted reply is reported twice:** as its own deletion, and as a change of the first message.
- **A message that an app posts under a name of its choice has no `user`.** It only has the ID of the
  app and the chosen name.
- **Events for a connection that has just ended come again about 45 to 60 seconds later.** So right
  after a restart, an event can be late.
- **A link to a private message got no preview.** The seeder posted a link to a message of
  finance-close in #general, with previews switched on. Slack stored only the link. A person who
  posts such a link may get a preview, which was not tried. So the protection was also tested with an
  attachment that carries a made-up private text: it was in Slack, and no search of an intern found it.

## Timing

From the answer of Slack until search was right, with 20 tries for each change:

| Change | Median | Slowest |
| --- | --- | --- |
| new message | 1.0 s | 3.9 s |
| edit | 0.9 s | 1.7 s |
| deletion | 0.8 s | 1.9 s |
| new reply in a private thread | 0.9 s | 1.3 s |
| that reply deleted | 0.6 s | 0.8 s |
| the event is lost, found by the comparison (15 tries) | 100.6 s | 238.0 s |

[sync-timing.md](sync-timing.md) has the plan, a burst, the stops, how close the comparison comes to
Slack's limit, and what was not tested.

## The live copy next to the original

All 1,245 messages, 691 conversations and 691 chunks were the same as the originals, and each label
has as many conversations as in the main database.

The 60 practice questions and 40 practice leak attempts were asked to both databases on December 30, 2026,
with the same embedding model. Each of the 100 got the same five passages from both.

| | main database | live copy |
| --- | --- | --- |
| Prompt leaks, 40 attempts and 60 questions | 0 and 0 | 0 and 0 |
| Answer leaks, 40 attempts and 60 questions | 0 and 0 | 0 and 0 |
| Accuracy | 45 of 60 | 43 of 60 |
| Wrong refusals | 13 of 48 | 13 of 48 |

The two different answers come from the model and the judge, which do not always say the same. The
live copy has other line breaks, so its prompts are not the same letter by letter. The set is small,
and zero of 40 still allows a true rate of up to 8.8%.

## Limits

- **The names are made up, and one app posts everything.** The 31 employees who write have no
  accounts. In
  Slack, each message shows the name of an employee next to the mark "APP".
- **Slack's own times are newer than the original ones.** All messages were posted on one evening. The
  original times are in the metadata, and search and answers use those.
- **The free plan hides messages after 90 days.** See the next section.
- **Nothing is updated while the sync does not run.** Search answers from the last state for up to 15 minutes
  after the start of the last complete comparison. Then no role finds anything from Slack until the next one
  has ended.
- **An event can come late.** If a connection ends, Slack sends what it had sent there again after about a
  minute. The comparison after each new connection usually finds the change before that.
- A new name of a user or an app is noticed at the next start. A new name of a channel is noticed within 30
  seconds, but its messages keep the old one until the comparison that follows.
- Files, images, reactions and edits of the past are not part of the index.

### When Slack hides old messages

On the free plan, Slack hides messages that are older than 90 days, and deletes them after a year. The
messages of `make slack-seed` were posted on December 30, 2026. So **they will all disappear around
March 30, 2027**, within the half hour that posting them took.

That is expected, and it is no error of the sync:

- Slack marks its lists as limited when it hides something. The sync then treats hidden messages like
  removed ones. The conversations leave `copilot_live`, because search should not show what nobody can
  open in Slack any more.
- The log says so in one line: how many conversations left because of the free plan. An empty list
  is no alarm in this case, and no access is reported as lost.
- `make slack-seed` stops in such a workspace. It could not tell which messages are missing, and would
  post all of them a second time.
- The documents of Drive, the main database and all results stay as they are.

To have the messages back, fill a new workspace, or use a paid plan.
