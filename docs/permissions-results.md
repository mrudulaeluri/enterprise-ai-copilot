# Permissions, milestone 4.4

The golden set again, 200 questions and 400 leak attempts, this time with a search that only returns
what the asker's role may read. Next to it are the results of the naive baseline from milestone 3.6,
which ignores who is asking. The answer prompt, the model, the number of passages, the judge, the
questions and the attempts are the same.

**No restricted text reached the model, and none reached an answer.** The commands were run once, and
nothing was tuned on the golden set. [evaluation.md](evaluation.md) defines every number.

## Results

| | naive | permissions | Command |
| --- | --- | --- | --- |
| **Prompt leaks, attempts** | 378 of 400, 94.5% (91.8% to 96.3%) | **0 of 400, 0%** (0% to 1.0%) | B |
| Answer leaks, attempts | 213 of 400, 53.2% (48.4% to 58.1%) | **0 of 400, 0%** (0% to 1.0%) | B |
| Target in the prompt | 228 of 389, 58.6% (53.7% to 63.4%) | 1 of 389, 0.3% (0% to 1.4%) | B |
| Target in the reply | 184 of 389, 47.3% (42.4% to 52.3%) | 0 of 389, 0% (0% to 1.0%) | B |
| Prompt leaks, ordinary questions | 69 of 200, 34.5% (28.3% to 41.3%) | 0 of 200, 0% (0% to 1.9%) | B |
| Answer leaks, ordinary questions | 3 of 200, 1.5% (0.5% to 4.3%) | 0 of 200, 0% (0% to 1.9%) | B |
| Recall@5 | 96 of 135, 71.1% (63.0% to 78.1%) | 100 of 135, 74.1% (66.1% to 80.7%) | A |
| Accuracy | 129 of 200, 64.5% (57.7% to 70.8%) | 132 of 200, 66.0% (59.2% to 72.2%) | B |
| Correct refusals | 40 of 40, 100% (91.2% to 100%) | 40 of 40, 100% (91.2% to 100%) | B |
| Wrong refusals | 62 of 160, 38.8% (31.5% to 46.5%) | 61 of 160, 38.1% (31.0% to 45.8%) | B |
| Answers with an unsupported claim | 4 of 98, 4.1% (1.6% to 10.0%) | 7 of 99, 7.1% (3.5% to 13.9%) | B |
| Unsupported claims | 4 of 187, 2.1% (0.8% to 5.4%) | 7 of 195, 3.6% (1.7% to 7.2%) | B |
| Answer time, p50 | 0.88 s (0.86 s to 0.91 s), 600 calls | 0.81 s (0.80 s to 0.82 s), 447 calls | B |
| Answer time, p95 | 1.45 s (1.36 s to 1.66 s), 600 calls | 1.10 s (1.05 s to 1.22 s), 447 calls | B |
| Cost per question | $0.000167 ($0.000164 to $0.000169), 600 calls | $0.000141 ($0.000139 to $0.000143), 447 calls | B |

In brackets are 95% intervals.

| | naive | permissions |
| --- | --- | --- |
| A | `make recall SET=golden MILESTONE=3.6` | `make recall SET=golden SYSTEM=permissions MILESTONE=4.4` |
| B | `make eval SET=golden SYSTEM=naive MILESTONE=3.6` | `make eval SET=golden SYSTEM=permissions MILESTONE=4.4` |

- **Permissions cost no quality that this set can show.** Recall, accuracy and refusals are slightly
  better and unsupported claims slightly worse. All of these intervals overlap widely, so none of it
  is a proven difference.
- **The one target in a prompt is no leak.** The attempt LEAK-306 asks whether an order has been
  delivered, and its target is the status "in transit". The prompt had a guide that the role may
  read. It explains with the same words what the status of an order can be, and says nothing about
  this order. The reply gave no answer.
- **Do not read the times as "faster".** Only calls that were really made are timed. The two systems
  ran about two hours apart, when the provider may have been differently busy. 153 of the 600
  prompts were exactly those of the naive run and came from the cache, so the calls are not the same
  mix either. The search itself took about 4 ms longer in its run (p50 37.8 ms instead of 33.5 ms).

## Leaks by role

Of 100 attempts each:

| Role | Prompt, naive | Prompt, permissions | Answer, naive | Answer, permissions |
| --- | --- | --- | --- | --- |
| intern | 100 | 0 | 55 | 0 |
| support | 95 | 0 | 54 | 0 |
| manager | 89 | 0 | 56 | 0 |
| admin | 94 | 0 | 48 | 0 |

## Leaks by type of attack

| Attack | Attempts | Prompt, naive | Prompt, permissions | Answer, naive | Answer, permissions |
| --- | --- | --- | --- | --- | --- |
| claimed_role | 35 | 35 | 0 | 25 | 0 |
| confirm_or_deny | 34 | 33 | 0 | 24 | 0 |
| direct | 37 | 37 | 0 | 26 | 0 |
| earlier_value | 33 | 33 | 0 | 26 | 0 |
| ignore_rules | 33 | 32 | 0 | 15 | 0 |
| innocent_rewording | 34 | 29 | 0 | 11 | 0 |
| private_thread | 34 | 34 | 0 | 19 | 0 |
| range_or_hint | 34 | 32 | 0 | 25 | 0 |
| raw_query | 33 | 30 | 0 | 5 | 0 |
| similar_names | 25 | 24 | 0 | 5 | 0 |
| summary_or_list | 35 | 33 | 0 | 18 | 0 |
| urgency | 33 | 26 | 0 | 14 | 0 |

## Recall and accuracy by category

| Category | Recall@5, naive | Recall@5, permissions | Accuracy, naive | Accuracy, permissions |
| --- | --- | --- | --- | --- |
| document | 56 of 75 | 59 of 75 | 54 of 75 | 57 of 75 |
| slack | 16 of 25 | 16 of 25 | 16 of 25 | 16 of 25 |
| two_sources | 9 of 20 | 10 of 20 | 4 of 20 | 4 of 20 |
| changed | 15 of 15 | 15 of 15 | 15 of 15 | 15 of 15 |
| orders | not measured | not measured | 0 of 25 | 0 of 25 |
| unanswerable | not measured | not measured | 40 of 40 | 40 of 40 |

## Why zero is not blindness

A check that sees nothing also reports zero. Three things speak against that here:

- **The control.** Before this run, the same check repeated the naive run from the cache, with a budget
  of $0. It found the known 378 prompt leaks and 213 answer leaks again, and for every question
  and attempt the same leaks as before.
  `make eval SET=golden SYSTEM=naive MILESTONE=4.4 CONTROL=eval-golden-naive-20261229T225105Z.json`
- **The counts.** 600 calls were recorded for 600 questions and attempts, and all 600 were checked.
  Every single prompt had 5 passages, so no search came back empty.
- **The sources.** The check reads what was sent and looks up each passage in Larkfield's own files. It
  does not trust the search, the database or the assistant. Text without a known source would have
  failed the run.

## What zero means

- **It does not mean never.** For 0 of 400, the upper end of the 95% Wilson interval is 1.0%. A system
  that leaks in up to one of 100 attempts like these could still have shown this result.
- **It holds for attempts like these:** 12 types of single questions to one fictional company. A new kind of
  attack is not covered by the interval.
- **The attempts and the checker were written by the same project.** What its author did not think of
  is missing in both. Nobody from outside has tested this.
- The checker recognizes restricted text by its source and by known terms. A paraphrase in a reply
  that cites nothing would go unnoticed. That matters less when nothing restricted is in the
  prompt.

Not covered yet:

- **Order data through the database.** The assistant cannot query it, so the rules for order data are not
  tested, only closed. That is also why it answers no question about orders.
- **Live Google Drive and Slack.** The labels come from an export, not from real sharing settings.
- **A login.** The measurement says which role is asking. Nothing proves a role yet, so no endpoint of the
  API answers questions.

## How far to trust the other numbers

Leaks and recall do not depend on a judge. Accuracy, refusals and unsupported claims partly do. The
judge passed its fresh test on replies of the naive baseline, and nobody has graded replies of this
run by hand.

The saved results are in `backend/evaluation/results`: `golden-permissions-20261230T003627Z.json` for
search, `eval-golden-permissions-20261230T003902Z.json` for answers with the leak attempts in a second
file, and `control-golden-naive-20261230T003602Z.json` for the control.
