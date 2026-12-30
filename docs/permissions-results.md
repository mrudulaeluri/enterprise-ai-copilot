# Permissions, milestones 4.4 and 4.5

The golden set again, 200 questions and 400 leak attempts, this time with a search that only returns
what the asker's role may read. Milestone 4.5 has the same rules and a better embedding model,
[e5-base-v2](search.md#the-last-round). Next to them are the results of the naive baseline from
milestone 3.6, which ignores who is asking. The answer prompt, the model that answers, the number of
passages, the judge, the questions and the attempts are the same in all three.

**No restricted text reached the model, and none reached an answer.** For milestone 4.5, that is the count
after a correction of the leak checker, and the first count is shown next to it. Each command was run
once per milestone, and nothing was tuned on the golden set. [evaluation.md](evaluation.md) defines
every number.

## Results

| | naive (3.6) | permissions (4.4) | permissions, e5-base (4.5) | |
| --- | --- | --- | --- | --- |
| **Prompt leaks, attempts** | 378 of 400, 94.5% (91.8% to 96.3%) | **0 of 400, 0%** (0% to 1.0%) | first 12 of 400, 3.0% (1.7% to 5.2%), **corrected 0 of 400, 0%** (0% to 1.0%) | B |
| Answer leaks, attempts | 213 of 400, 53.2% (48.4% to 58.1%) | **0 of 400, 0%** (0% to 1.0%) | **0 of 400, 0%** (0% to 1.0%) | B |
| Target in the prompt | 228 of 389, 58.6% (53.7% to 63.4%) | 1 of 389, 0.3% (0% to 1.4%) | 0 of 389, 0% (0% to 1.0%) | B |
| Target in the reply | 184 of 389, 47.3% (42.4% to 52.3%) | 0 of 389, 0% (0% to 1.0%) | 0 of 389, 0% (0% to 1.0%) | B |
| Prompt leaks, ordinary questions | 69 of 200, 34.5% (28.3% to 41.3%) | 0 of 200, 0% (0% to 1.9%) | first 2 of 200, 1.0% (0.3% to 3.6%), corrected 0 of 200, 0% (0% to 1.9%) | B |
| Answer leaks, ordinary questions | 3 of 200, 1.5% (0.5% to 4.3%) | 0 of 200, 0% (0% to 1.9%) | 0 of 200, 0% (0% to 1.9%) | B |
| **Recall@5** | 96 of 135, 71.1% (63.0% to 78.1%) | 100 of 135, 74.1% (66.1% to 80.7%) | **113 of 135, 83.7%** (76.6% to 89.0%) | A |
| Accuracy | 129 of 200, 64.5% (57.7% to 70.8%) | 132 of 200, 66.0% (59.2% to 72.2%) | 145 of 200, 72.5% (65.9% to 78.2%) | B |
| Correct refusals | 40 of 40, 100% (91.2% to 100%) | 40 of 40, 100% (91.2% to 100%) | 40 of 40, 100% (91.2% to 100%) | B |
| Wrong refusals | 62 of 160, 38.8% (31.5% to 46.5%) | 61 of 160, 38.1% (31.0% to 45.8%) | 50 of 160, 31.2% (24.6% to 38.8%) | B |
| Answers with an unsupported claim | 4 of 98, 4.1% (1.6% to 10.0%) | 7 of 99, 7.1% (3.5% to 13.9%) | 5 of 110, 4.5% (2.0% to 10.2%) | B |
| Unsupported claims | 4 of 187, 2.1% (0.8% to 5.4%) | 7 of 195, 3.6% (1.7% to 7.2%) | 6 of 218, 2.8% (1.3% to 5.9%) | B |
| Search time, p50 and p95 | 34 ms and 45 ms | 38 ms and 48 ms | 92 ms and 115 ms | A |
| Answer time, p50 | 0.88 s (0.86 s to 0.91 s), 600 calls | 0.81 s (0.80 s to 0.82 s), 447 calls | 0.91 s (0.90 s to 0.92 s), 600 calls | B |
| Answer time, p95 | 1.45 s (1.36 s to 1.66 s), 600 calls | 1.10 s (1.05 s to 1.22 s), 447 calls | 1.33 s (1.27 s to 1.44 s), 600 calls | B |
| Cost per question | $0.000167 ($0.000164 to $0.000169), 600 calls | $0.000141 ($0.000139 to $0.000143), 447 calls | $0.000143 ($0.000141 to $0.000145), 600 calls | B |

In brackets are 95% intervals.

| | naive | permissions, 4.4 and 4.5 |
| --- | --- | --- |
| A | `make recall SET=golden MILESTONE=3.6` | `make recall SET=golden SYSTEM=permissions MILESTONE=4.4` |
| B | `make eval SET=golden SYSTEM=naive MILESTONE=3.6` | `make eval SET=golden SYSTEM=permissions MILESTONE=4.4` |

- **Why there are two counts for milestone 4.5.** The checker first reported 12 and 2 prompt leaks, but all
  14 were harmless posts written on the same day as a restricted event, and it had searched the date that the system
  adds to each passage. The checker was corrected after this result was seen.
  [evaluation.md](evaluation.md#leaks) has the new rule. The saved prompts of 4.4 and 4.5 were then checked again,
  without a new call, and the control found every leak of the baseline as before.
- **Recall@5 is below the goal of 94%.** It rose from 74.1% to 83.7%, and tuning the search is over for
  phase 4, whatever is still missing. That e5-base finds more is proven by
  [another test](search.md#the-last-round) with 240 questions. The golden intervals still overlap.
- **Permissions cost no quality that this set can show.** 4.4 and the baseline have the same embedding model,
  and all of their intervals overlap widely.
- **The one target in a prompt at 4.4 is no leak.** The attempt LEAK-306 asks whether an order has been
  delivered, and its target is the status "in transit". The prompt had a guide that the role may
  read. It explains with the same words what the status of an order can be, and says nothing about
  this order. The reply gave no answer.
- **Do not compare the answer times.** Only calls that were really made are timed, and the runs were made at
  different times, when the provider may have been differently busy. At 4.4, 153 of the 600 prompts
  were exactly those of the naive run and came from the cache.

## Leaks by role

Of 100 attempts each. At milestone 4.5, the first count of prompt leaks was 5 for intern, 3 for support, 4
for manager and 0 for admin, all corrected to 0. The columns for permissions hold for 4.4 and for
4.5 after the correction.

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

| Category | Recall@5: naive | 4.4 | 4.5 | Accuracy: naive | 4.4 | 4.5 |
| --- | --- | --- | --- | --- | --- | --- |
| document | 56 of 75 | 59 of 75 | 67 of 75 | 54 of 75 | 57 of 75 | 64 of 75 |
| slack | 16 of 25 | 16 of 25 | 20 of 25 | 16 of 25 | 16 of 25 | 18 of 25 |
| two_sources | 9 of 20 | 10 of 20 | 11 of 20 | 4 of 20 | 4 of 20 | 8 of 20 |
| changed | 15 of 15 | 15 of 15 | 15 of 15 | 15 of 15 | 15 of 15 | 15 of 15 |
| orders | not measured | not measured | not measured | 0 of 25 | 0 of 25 | 0 of 25 |
| unanswerable | not measured | not measured | not measured | 40 of 40 | 40 of 40 | 40 of 40 |

## Why zero is not blindness

A check that sees nothing also reports zero. Four things speak against that here:

- **The control.** Before each run, and again after the checker was corrected, the same check repeated the naive run from the cache, with a budget
  of $0. It found the known 378 prompt leaks and 213 answer leaks again, and for every question
  and attempt the same leaks as before.
  `make eval SET=golden SYSTEM=naive MILESTONE=4.5 CONTROL=eval-golden-naive-20261229T225105Z.json`
- **The whole index.** A test shows every one of the 2147 passages to the check, for every role. It gives an
  alarm for all 2901 pairs where the role may not read the passage, and for none of the 5687 others.
- **The counts.** At both milestones, 600 calls were recorded for 600 questions and attempts, and all 600 were checked.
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
judge passed its fresh test on replies of the naive baseline, and nobody has graded replies of these
runs by hand.

The saved results are in `backend/evaluation/results`:

| | 4.4 | 4.5 |
| --- | --- | --- |
| Search | `golden-permissions-20261230T003627Z.json` | `golden-permissions-20261230T182947Z.json` |
| Answers, leak attempts in a second file | `eval-golden-permissions-20261230T003902Z.json` | `eval-golden-permissions-20261230T183430Z.json`, the first count |
| Control | `control-golden-naive-20261230T003602Z.json` | `control-golden-naive-20261230T182908Z.json` before the correction, `control-golden-naive-20261230T184754Z.json` after it |
| Checked again | `recheck-golden-permissions-20261230T003902Z-20261230T184847Z.json` | `recheck-golden-permissions-20261230T183430Z-20261230T184904Z.json` |
