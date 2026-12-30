# Ingest and search

`make up` fills a search index with Larkfield's documents and Slack messages, and
`make ingest` brings it up to date after a change. Search returns the closest pieces of
text that the asker's role may read. [answers.md](answers.md) explains how an answer is made from them.

**Every search for a user needs a role.** [permissions.md](permissions.md) explains how it is
enforced. Nothing in the API may import the search code before there is a login, because a role in
a request could be made up. A test checks this.

The naive baseline has a search of its own, which ignores permissions and connects as the admin
user. It is in `backend/evaluation/naive_search.py`, a folder that no image contains.

## From a source to the index

1. `larkfield.export --for-ingest` writes the texts with the metadata that Google Drive and
   Slack would have, and with the access label of each document and channel. The normal export also
   shows the recorded facts, which are the answer key for the test questions. The reader refuses
   files that contain them.
2. `copilot.sources` defines what a source has to provide. `copilot.exported_files` reads the
   exported files. Connectors for Google Drive and Slack can implement the same interface.
3. `copilot.ingest` compares the source with the index and works only on the differences. All
   changes happen in one transaction, so a search never sees half of them. A source without a
   known label is left out, and the log names it.

The tables are `kb.documents` and `kb.chunks`. A Slack thread is stored as a document, and so
are the messages of one channel and day that belong to no thread. Days are counted in UTC.

## Chunks

- A section of a document is one chunk. If it is too long for the model, it is split between
  paragraphs, then between list items and last between sentences. A sentence is never cut.
- A Slack thread is one chunk, with its authors and dates. A thread that is too long stays
  whole, and ingest logs a warning, because the model ignores the end of it.
- The model reads the title and the heading in front of the text.
- The ID of a chunk is a hash of the document ID, the heading and the text. Editing one section
  leaves the other chunks and their embeddings as they are.

## Model

[all-MiniLM-L6-v2](https://huggingface.co/sentence-transformers/all-MiniLM-L6-v2) at a fixed
revision is the baseline. It runs on the CPU, reads up to 256 tokens and returns 384 numbers. It
is part of the `ingest` image, which needs no network access to use it.

Search compares the question with every chunk and has no approximate index. With a few thousand
chunks that is fast, and the filter for permissions loses no result.

```sh
docker compose run --rm ingest python -m copilot.search intern "How long may freight stay on the dock?"
```

## Choosing the settings

This rule was written before the first experiment.

1. Only the side `tune` of the search questions is used to compare settings. The main number is
   recall@5, as the asking role, with permissions on.
2. The winner is the setting with the highest recall@5 on `tune` whose search takes at most 300 ms at
   p95 on the development machine, including the embedding of the question. If settings are within
   2 questions of each other, the simpler one wins. Simpler means fewer steps in the search, and
   with equal steps the smaller model.
3. The side `check` is used once, for the winner next to the current search. If the winner is not
   better there, it is not built.
4. Every setting that was tried is listed here with its result, also the bad ones.

The golden set takes no part. It is asked once, after the winner has been built.

## Recall

`make recall` asks the practice questions, unless told otherwise, and reports recall@5 and
recall@10. It measures the naive search, and `make recall SYSTEM=permissions` measures the search
as the role that each question names. A question counts
as found if every fact it needs has a correct source among the results. Questions about orders
alone and questions without an answer are left out. Each run is saved in
`backend/evaluation/results`.

The golden questions are reserved for milestones. The script refuses to use them unless
the milestone is named: `make recall SET=golden MILESTONE=3.6`. [baseline.md](baseline.md) has that
result.
