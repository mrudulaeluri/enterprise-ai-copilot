# Ingest and search

`make up` fills a search index with Larkfield's documents and Slack messages, and
`make ingest` brings it up to date after a change. Search returns the closest pieces of
text that the asker's role may read. [answers.md](answers.md) explains how an answer is made from them.

**Every search for a user needs a role.** [permissions.md](permissions.md) explains how it is
enforced. Nothing in the API may import the search code before there is a login, because a role in
a request could be made up. A test checks this.

The naive baseline has a search of its own, which ignores permissions and connects as the admin
user. It is in `backend/evaluation/naive_search.py`, a folder that no image contains. It also keeps
its first embedding model, in a database of its own (`naive_baseline`), which `make eval` and
`make recall` create on the same server when they need it.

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

- A section of a document is one chunk. If it has more than 256 tokens, it is split between
  paragraphs, then between list items and last between sentences. A sentence is never cut.
- A Slack thread is one chunk, with its authors and dates. A thread that is too long stays
  whole, and ingest logs a warning, because the model may not read the end of it.
- The model reads the title and the heading in front of the text.
- The ID of a chunk is a hash of the document ID, the heading and the text. Editing one section
  leaves the other chunks and their embeddings as they are.

## Model

[e5-base-v2](https://huggingface.co/intfloat/e5-base-v2) at a fixed revision, chosen in
[the last round](#the-last-round). It runs on the CPU, reads up to 512 tokens and returns 768
numbers. Questions get the prefix "query: " and texts "passage: ", as the model was trained. It is part
of the `ingest` image, which needs no network access to use it.

Until milestone 4.4 the model was
[all-MiniLM-L6-v2](https://huggingface.co/sentence-transformers/all-MiniLM-L6-v2). Both count tokens in
the same way and chunks still have at most 256, so the chunks are the same as before. Vectors of
different models are never compared: the migration to the new model empties the index, a column takes
only vectors of one length, each chunk stores the name of its model, and search looks only at
chunks of the model that it uses. Ingest then builds the index again in one transaction. Until it
is done, search finds nothing.

Search compares the question with every chunk and has no approximate index. With a few thousand
chunks that is fast, and the filter for permissions loses no result.

```sh
docker compose run --rm ingest python -m copilot.search intern "How long may freight stay on the dock?"
```

## Choosing the settings

This rule was written before the first experiment. [The last round](#the-last-round) changed parts
of it.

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

## Experiments

`make up`, then `uv run python -m evaluation.search_lab` in `backend` repeats all of them. Each
embedding model gets a database of its own, and `--drop` deletes them. All settings search the same
2147 chunks, with the filter by role and row-level security, and return the same number of results.

Recall@5 on `tune`. "Fixed / broke" compares with the current search.

| Setting | All | document | slack | two_sources | changed | Fixed / broke | p95 |
| --- | --- | --- | --- | --- | --- | --- | --- |
| MiniLM vectors, the search of milestone 4.4 | 56/102 | 37/57 | 9/18 | 4/15 | 6/12 | 0 / 0 | 46 ms |
| Keywords only | 27/102 | 17/57 | 3/18 | 3/15 | 4/12 | 7 / 36 | 5 ms |
| MiniLM and keywords, fused | 43/102 | 28/57 | 7/18 | 5/15 | 3/12 | 11 / 24 | 57 ms |
| bge-small-en-v1.5 | 58/102 | 38/57 | 10/18 | 4/15 | 6/12 | 10 / 8 | 57 ms |
| e5-small-v2 | 64/102 | 41/57 | 9/18 | 6/15 | 8/12 | 16 / 8 | 58 ms |
| snowflake-arctic-embed-m-v1.5 | 74/102 | 41/57 | 14/18 | 10/15 | 9/12 | 24 / 6 | 88 ms |
| MiniLM, reranker ms-marco-MiniLM-L2-v2 on 20 | 55/102 | 34/57 | 9/18 | 5/15 | 7/12 | 10 / 11 | 163 ms |
| the same on 30 | 53/102 | 33/57 | 7/18 | 5/15 | 8/12 | 9 / 12 | 223 ms |
| MiniLM, reranker ms-marco-MiniLM-L4-v2 on 20 | 67/102 | 41/57 | 12/18 | 6/15 | 8/12 | 16 / 5 | 259 ms |
| the same on 30 | 62/102 | 40/57 | 9/18 | 5/15 | 8/12 | 14 / 8 | 363 ms, too slow |
| MiniLM, reranker ms-marco-MiniLM-L6-v2 on 20 | 66/102 | 39/57 | 11/18 | 8/15 | 8/12 | 17 / 7 | 407 ms, too slow |
| the same on 30 | 65/102 | 38/57 | 11/18 | 8/15 | 8/12 | 16 / 7 | 552 ms, too slow |
| MiniLM, reranker mxbai-rerank-xsmall-v1 on 20 | 69/102 | 45/57 | 11/18 | 5/15 | 8/12 | 17 / 4 | 1032 ms, too slow |
| the same on 30 | 69/102 | 44/57 | 12/18 | 5/15 | 8/12 | 18 / 5 | 1562 ms, too slow |
| arctic and keywords, fused | 48/102 | 30/57 | 7/18 | 6/15 | 5/12 | 14 / 22 | 106 ms |
| arctic, reranker L4 on 20 | 67/102 | 42/57 | 11/18 | 5/15 | 9/12 | 20 / 9 | 324 ms, too slow |
| arctic, reranker L6 on 20 | 67/102 | 38/57 | 12/18 | 8/15 | 9/12 | 20 / 9 | 451 ms, too slow |
| arctic, reranker mxbai on 20 | 70/102 | 42/57 | 13/18 | 5/15 | 10/12 | 19 / 5 | 1179 ms, too slow |
| arctic and keywords, reranker L4 on 20 | 60/102 | 36/57 | 9/18 | 7/15 | 8/12 | 18 / 14 | 395 ms, too slow |

- **Keywords make it worse.** The score may not use how rare a word is, because that would depend on
  texts the asker may not read. Without it, common words count as much as the telling ones.
- **Rerankers help the current model, but not arctic.** The one that helps most,
  mxbai, is far too slow here.
- **Chunk settings were not tried.** With arctic, no missed text that could be examined was cut: they
  are complete sections or threads of at most 678 characters.

By the rule, the winner on `tune` is **snowflake-arctic-embed-m-v1.5** alone, with 74 of 102.

**It was not better on `check`.** Both searches find 30 of 50 there, so it was not built, and the
golden set was not asked.

| Side `check`, recall@5 | All | document | slack | two_sources | changed | p95 |
| --- | --- | --- | --- | --- | --- | --- |
| Current search | 30/50 | 15/27 | 5/9 | 4/8 | 6/6 | 44 ms |
| arctic | 30/50 | 16/27 | 4/9 | 4/8 | 6/6 | 99 ms |

All models allow commercial use (MIT or Apache 2.0), are pinned to a revision in
`evaluation/search_lab.py`, load from safetensors and run no code of their repository. The times of
bge, e5 and the two keyword settings on MiniLM come from an earlier version of the script that asked
each question four times.

## The last round

These rules were written after the first round and before any further experiment.

**What changed, and why**

1. **`check` was too small.** With 50 questions, a real gain of 10 points would have been proven only
   about 3 times in 10. Its questions are used up, so they join `tune`, which now has all 152.
2. **The ban on word rarity was too strict.** Ranking may use how rare a word is, but only counted over
   the chunks that the asking role may read. Then a restricted text still cannot change what others
   get. Statistics over the whole index stay forbidden.
3. **The tuning ends.** There is one more round with at most 5 new settings, and then one final check.
   After that the search is not tuned any more in this phase, whatever the result.

The winner is chosen as before: the highest recall@5 on `tune` with a p95 of at most 300 ms, and the
simpler setting if they are within 2 questions. Times are measured one question at a time, with
nothing else running.

**Results on all 152 questions.** Every setting was run alone, one after the other, and asked each
question once.

| Setting | Within 5 | Within 10 | p95 | Fixed | Broke |
| --- | --- | --- | --- | --- | --- |
| Current search (all-MiniLM-L6-v2) | 86 | 105 | 52 ms | | |
| arctic-embed-m-v1.5 | 104 | 116 | 119 ms | 31 | 13 |
| 1. arctic and keywords with rarity per role | 82 | 108 | 441 ms | 23 | 27 |
| 2. The same, keywords with weight 0.2 | 97 | 117 | 446 ms | 29 | 18 |
| 3. **e5-base-v2** | **106** | 118 | 105 ms | 26 | 6 |
| 4. gte-modernbert-base | 105 | 116 | 123 ms | 26 | 7 |
| 5. e5-base-v2 and keywords with weight 0.2 | 98 | 116 | 467 ms | 26 | 14 |

- **What e5-base changed.** It fixed 12 questions about documents, 6 about Slack, 4 with two sources and
  4 about changed facts, and broke 2, 2, 1 and 1.
- **Keywords hurt**, with or without rarity. The questions use other words than the texts, so the words
  that do match are often the wrong ones. The rarity is BM25 with the usual constants (1.2 and
  0.75), and everything it counts comes from the chunks that the asking role may read. The weight 0.2
  was chosen before the run.
- **The winner is e5-base.** gte and arctic are within 2 questions, but they are not simpler: each of
  the three only replaces the embedding model.
- The two new models are [e5-base-v2](https://huggingface.co/intfloat/e5-base-v2) (MIT) and
  [gte-modernbert-base](https://huggingface.co/Alibaba-NLP/gte-modernbert-base) (Apache 2.0). Their
  exact revisions are in `evaluation/search_lab.py`. All models search the same 2147 chunks.

**The final test** uses 240 new questions, 60 for each role, about passages that were drawn at random.
They are frozen before the winner is known, and nobody scores them earlier. They are asked once with
the current search and once with the winner. The winner is built only if it finds more questions
within 5 results than the current search, and if the exact one-sided sign test on the questions that
only one of them finds gives p below 0.05. Otherwise the current search stays, and the golden set
is not asked.

**e5-base passed the final test.** It found 177 of the 240 questions within 5 results, and the
search of milestone 4.4 found 135. e5-base alone found 58, the old search alone found 16, and
p is 0.0000005.

| Within 5 results | Questions | Milestone 4.4 | e5-base |
| --- | --- | --- | --- |
| All | 240 | 135 (56.3%) | **177 (73.8%)** |
| intern | 60 | 36 | 49 |
| support | 60 | 41 | 43 |
| manager | 60 | 27 | 39 |
| admin | 60 | 31 | 46 |
| Documents | 196 | 114 | 142 |
| Slack | 44 | 21 | 35 |

The result is `search-final-20261230T181507Z.json` in `backend/evaluation/results`. The questions are
used up now: `evaluation/final_test.py` refuses to ask them again.
A note next to the file explains a wrong name in it.

**On the golden set,** asked once after e5-base had been built:

| | naive (3.6) | 4.4 | 4.5, e5-base |
| --- | --- | --- | --- |
| Recall@5 | 96 of 135, 71.1% (63.0% to 78.1%) | 100 of 135, 74.1% (66.1% to 80.7%) | **113 of 135, 83.7%** (76.6% to 89.0%) |
| Recall@10 | 110 of 135, 81.5% | 114 of 135, 84.4% | 123 of 135, 91.1% |
| Search time, p95 | 45 ms | 48 ms | 115 ms |

**This is below the goal of 94% for recall@5.** Tuning for phase 4 is over all the same.
[permissions-results.md](permissions-results.md) has the other golden results.

**What it costs.** The `ingest` image grew from 2.19 GB to 2.71 GB, and building the whole index takes
153 seconds instead of 38 on the development machine. Later runs embed only what has changed.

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
