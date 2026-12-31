# Google Drive

Larkfield's 297 documents can also live in a real Google Drive. A sync copies them into a
database of its own, `copilot_live`, with the same migrations, rules and locks as the main one.
The measurements keep using the fixed export in the main database, so an edit in Drive can never
change a test result.

## Setup

1. In the Google Cloud console, create a project and switch on the Google Drive API.
2. Create an OAuth client of the type "Desktop app" and save its file as
   `~/.config/larkfield/drive-uploader.json`. Add your own account as a test user.
3. Create a service account with a JSON key, and save the key as
   `~/.config/larkfield/drive-reader.json`. It needs no role in the project.
4. Run these commands:

```sh
make drive-login    # sign in as the uploader, in any browser on this computer
make drive-seed     # upload what is missing and share the root folder with the reader
make drive-compare  # compare every document with the original, chunk by chunk
make up             # start the database
make sync           # keep copilot_live up to date with Drive and Slack, until Ctrl+C
```

`make sync` also follows [Slack](slack.md). Without its files, that part stops with an error and Drive
goes on.

`make drive-login` prints an address, because Ubuntu under Windows may not be able to open the
browser. While the app has the status "Testing", Google ends a sign-in after 7 days. The sync does
not need it, only an upload does.

To search the live copy, run
`COPILOT_DB_NAME=copilot_live uv run --extra embeddings python -m copilot.search intern "..."` in
`backend`. `make reset` deletes the live copy too, and the next sync builds it again.

Everything secret stays in `~/.config/larkfield`, outside of the repository: the two credential
files, the token of the sign-in and `drive-folders.json` with the IDs of the folders. The programs
never log a token, an ID, an answer of Google, a title or a text. The secret scan knows what a service
account key, an OAuth client secret and a Google token look like.

## Two identities

| | uploader | reader |
| --- | --- | --- |
| Who | a person, who signs in | a service account |
| May | create files, and see only those that this app created (`drive.file`) | read what is shared with it (`drive.readonly`) |
| Used by | `make drive-seed` | `make sync`, `make drive-compare` |

The program that runs all the time cannot change anything in Drive, and the one that can write
cannot see the person's other files. The reader only gets access through the root folder.

## The upload

There is one root folder, seven top folders, their subfolders and the documents as Google Docs.
Title and dates are normal metadata of Drive. Author and status are file properties. The access
label and the recorded facts never go into Drive.

Google ignores the date of the last change while it converts Markdown, and overwrote it again some
seconds later for 24 of the 297 documents. So the program sets the dates after the upload and looks
again until all of them are right.

Every item carries a key, so a second run finds it and creates nothing twice, wherever the item is
now. If a request ends without a clear answer, the program first looks whether the file exists. It
does not change finished files, and no code in this project can delete a file for good or empty
the trash.

Google writes Markdown a little differently, for example `\$` for a dollar sign, `2.` for the
second item of a list and `:----` in tables. `copilot/drive/markdown.py` undoes these habits and
nothing else. One thing cannot come back: our files break long lines, and a Google Doc has no
place for that. A paragraph is one line there. The words are the same.

### If Google does not let the program share the folder

`make drive-seed` shares the root folder with the reader. In the first real run, Google refused this
with `403 appNotAuthorizedToChild`, "The user may not have granted the app write access to all of the
children". **The cause is unknown.** Google's error guide does not list this reason. What was checked:

- There was no foreign item in the folder. The reader later saw exactly the 297 documents and 67
  folders that the program had created.
- The app was allowed to share the folder, according to the folder's own capabilities.
- A small test folder with a subfolder and a document could be shared in the same way.

The folder can be shared by hand instead. Open it in Drive, choose Share, enter the `client_email` from
`drive-reader.json` as a Viewer, and switch off "Notify people". `make drive-seed` accepts a folder
that is already shared.

## How labels work

The label of a file comes from the top folder it is in, however deep. The top folder is known by its
saved ID. Renaming a folder changes nothing, and neither does another folder with the same name.

A file has no label, and is not searchable, if it is

- outside of the root folder, or directly in it,
- in a folder that is not one of the seven or below one of them,
- below two of the seven, because one was moved into the other,
- in the trash, or in a folder that is in the trash,
- not a Google Doc. Shortcuts, PDFs and everything else are skipped.

The sync reports each such file once, with its ID and the reason.

## What the sync does

Every 30 seconds:

1. It asks Drive for changes. Every 4 minutes, and whenever a folder has changed, it also compares
   the complete list of files with the index.
2. It settles labels and removals. No text is fetched before this is done.
3. It fetches new texts until the next round begins.
4. It saves its position in Drive's list of changes, but only if no text is missing. After a crash
   it reads the same changes again, and whatever is stored already is skipped.

What keeps it safe:

- **An error is not a deleted file.** A list with a missing page is an error, and the round is
  repeated. A list also never decides alone: before a searchable file is removed or gets another
  label, the sync reads this file and its folders directly.
- **A new label never opens an old text.** If a file was edited and moved, its old text could
  contain what was taken out before the move. It gets the label `withheld`, which no role may read,
  until the new text is there.
- **The label is read again after the text,** in case the file moved in between.
- **If the reader suddenly sees nothing,** all rows of Drive get the label `withheld` and the sync
  stops with an error. When the access is back, the next start gives the labels back.
- **Only one sync runs** on a database at a time.
- **Every row knows its source.** Bringing Drive up to date never touches the rows of Slack.

### What counts as checked

Search leaves Drive out if its access was not checked in the last 15 minutes, see
[permissions.md](permissions.md#sources-that-nobody-has-checked-lately). For Drive, a check counts only if

- the root folder was there and shared with the reader,
- the **complete** list of files was read, every page of it, and compared with the index,
- the label of each file that differed is stored, and each file that has to go is removed.

That happens every 4 minutes, and whenever a folder has changed. A round that only asks Drive for changes does
not count, because Drive could have missed one. Neither does a round in which a single file could not be
read. New texts may still be missing, because they say nothing about access. The time that counts is the
start of the check.

`sync.comparisons` has the time when Drive was last compared completely and no text was missing.

`sync.events` records each change: what happened, the old and the new label, and three times. These
are when Drive says it happened, when the sync noticed it, and when it took effect. The first one is
empty if only the complete comparison found the change, because Drive then gives no time. If a
folder changed, its files get the time of the folder.

### Finding a file from the log

The log has no ID, because an ID leads straight to a file. It shows a code like `#1a2b3c4d` instead, which
is always the same for the same file. The admin user finds the ID in the live database:

```sql
SELECT DISTINCT source, external_id FROM sync.events
WHERE left(encode(sha256(convert_to(external_id, 'UTF8')), 'hex'), 8) = '1a2b3c4d';
```

A file that never was searchable, such as a PDF in a new place, is not in this table. The log then says only
what is wrong with it.

## What Google really reports

The documentation does not say whether the files in a moved or deleted folder are reported one by
one. This is what the reader saw on December 30, 2026, with a folder that held two documents:

| Change of the folder | Reported |
| --- | --- |
| moved to another top folder | only the folder, none of the files |
| moved to the trash, or restored | the folder, and each file about 3 seconds later |
| moved out of the root, so the reader lost access | the folder and each file, as removed |

A folder was never deleted for good, because this project does not do that. The fake server of the
tests covers both cases, with and without the files. The complete comparison after each change of a
folder makes the sync independent of it.

## Timing

From the answer of Google until search was right, with 10 tries for each change:

| Change | Median | Slowest |
| --- | --- | --- |
| new file | 12.8 s | 23.3 s |
| edited text | 21.3 s | 32.7 s |
| moved to a more restricted folder, gone for those who may not read it | 17.6 s | 25.5 s |
| moved to the trash | 13.8 s | 25.5 s |
| Drive reports nothing, found by the comparison (15 tries) | 125.3 s | 238.7 s |

[sync-timing.md](sync-timing.md) has the plan, all changes, a burst, the stops and what was not tested.

## Limits

- **The folder decides.** If a single file or subfolder is shared with more or fewer people in Drive,
  the sync does not look at that.
- **All files belong to one Google account.** Drive has no accounts for Larkfield's employees, because
  they are made up. That is why author and status are file properties. They cannot be seen or changed
  in the normal Drive window, and a new file without them gets the name of its owner as the author.
- **There is a delay.** A change needs up to 30 seconds and the time to read it. Until then the old label
  counts. If Drive does not report a change, the comparison finds it after up to about 4 minutes.
- **Nothing is updated while the sync does not run.** Search answers from the last state for up to 15 minutes
  after the last complete check. Then no role finds anything from Drive until the sync has checked it again.
- **Texts are read one after the other,** about 1.7 seconds each. The first run takes about 9 minutes,
  and a new file waits if many others changed before it. Labels and removals do not wait for texts.
- Comments, suggestions and images are not part of the index. A text of more than 10 MB
  cannot be exported and is left out.
