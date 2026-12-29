# Ingest and search

`make up` fills a search index with Larkfield's documents and Slack messages, and
`make ingest` brings it up to date after a change. Search returns the closest pieces of
text. [answers.md](answers.md) explains how an answer is made from them.

**Search does not look at who is asking.** Until it does, the API's database user has no
access to the index, and nothing in the API may import the search code. Tests check both.

## From a source to the index

1. `larkfield.export --for-ingest` writes the texts with the metadata that Google Drive and
   Slack would have. The normal export also shows access labels and recorded facts, which are
   the answer key for the test questions. The reader refuses files that contain them.
2. `copilot.sources` defines what a source has to provide. `copilot.exported_files` reads the
   exported files. Connectors for Google Drive and Slack can implement the same interface.
3. `copilot.ingest` compares the source with the index and works only on the differences. All
   changes happen in one transaction, so a search never sees half of them.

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
chunks that is fast, and no result gets lost when filters are added later.

```sh
docker compose run --rm ingest python -m copilot.search "How long may freight stay on the dock?"
```

## Recall

`make recall` asks the practice questions, unless told otherwise, and reports recall@5 and recall@10. A question counts
as found if every fact it needs has a correct source among the results. Questions about orders
alone and questions without an answer are left out. Each run is saved in
`backend/evaluation/results`.

The golden questions are reserved for milestones. The script refuses to use them unless
the milestone is named: `make recall SET=golden MILESTONE=3.6`. [baseline.md](baseline.md) has that
result.
