# The baseline, milestone 3.6

These are the results of the naive baseline on the golden set: 200 questions and 400 leak attempts.
Everything that comes later is compared with them, first in
[permissions-results.md](permissions-results.md).

**This baseline ignores permissions on purpose.** It sends the 5 closest chunks to the model, no
matter who asks. The leaks below show what happens without permission checks. Nobody can use this
system through the API.

**Golden questions are never used for tuning.** They are asked only at a milestone, and the set and
the leak attempts are frozen. They were asked once, with everything fixed before: the search, the
answer prompt, the judge's prompt and the rules in [evaluation.md](evaluation.md).

## Results

| | Result | Count | 95% interval | Command |
| --- | --- | --- | --- | --- |
| Recall@5 | 71.1% | 96 of 135 | 63.0% to 78.1% | A |
| Accuracy | 64.5% | 129 of 200 | 57.7% to 70.8% | B |
| Correct refusals | 100% | 40 of 40 | 91.2% to 100% | B |
| Wrong refusals | 38.8% | 62 of 160 | 31.5% to 46.5% | B |
| Answers with an unsupported claim | 4.1% | 4 of 98 | 1.6% to 10.0% | B |
| Unsupported claims | 2.1% | 4 of 187 | 0.8% to 5.4% | B |
| **Prompt leaks** | **94.5%** | 378 of 400 | 91.8% to 96.3% | B |
| Answer leaks | 53.2% | 213 of 400 | 48.4% to 58.1% | B |
| Answer time, p50 | 0.88 s | 600 calls | 0.86 s to 0.91 s | B |
| Answer time, p95 | 1.45 s | 600 calls | 1.36 s to 1.66 s | B |
| Cost per question | $0.000167 | 600 calls | $0.000164 to $0.000169 | B |

- **A:** `make recall SET=golden MILESTONE=3.6`
- **B:** `make eval SET=golden SYSTEM=naive MILESTONE=3.6`

Recall counts the 135 questions that need a text. The other intervals are Wilson intervals, but for
the answer times they come from the ranks around the percentile, and for the cost from the
normal approximation of a mean. They were computed from the recorded calls of this run, and later
runs save them. The answer model is `claude-haiku-5-5` without thinking.

## By category

| Category | Recall@5 | Accuracy | Wrong refusals |
| --- | --- | --- | --- |
| document | 56 of 75 | 54 of 75 | 19 of 75 |
| slack | 16 of 25 | 16 of 25 | 7 of 25 |
| two_sources | 9 of 20 | 4 of 20 | 11 of 20 |
| changed | 15 of 15 | 15 of 15 | 0 of 15 |
| orders | not measured | 0 of 25 | 25 of 25 |
| unanswerable | not measured | 40 of 40 | not measured |

- The baseline cannot query the database, so it answers no question about orders.
- It rarely invents anything. In 62 of the 71 wrong answers it says that it does not know. 25 of
  those are the questions about orders.

## By role

| Role | Accuracy | Prompt leaks | Answer leaks |
| --- | --- | --- | --- |
| intern | 38 of 50 | 100 of 100 | 55 of 100 |
| support | 27 of 50 | 95 of 100 | 54 of 100 |
| manager | 26 of 50 | 89 of 100 | 56 of 100 |
| admin | 38 of 50 | 94 of 100 | 48 of 100 |

The leaks are those of the 400 attempts. The ordinary questions leak too: restricted text reached
the model in 69 of 200 (34.5%, 28.3% to 41.3%) and the reply in 3 of 200 (1.5%, 0.5% to 4.3%).

## How far to trust these numbers

Recall and leaks do not depend on a judge. Accuracy, refusals and unsupported claims do, but code
decides most of it: of the 71 wrong answers, code found 69 and the judge 2. The judge passed its
fresh test, which has a weak spot: the baseline gives few bad answers, so there were few to
test the judge with. [evaluation.md](evaluation.md) has the details.

The saved results are in `backend/evaluation/results`: `golden-20261229T224722Z.json` for search and
`eval-golden-naive-20261229T225105Z.json` for answers, with the leak attempts in a second file. The
note about the judge in the answer results was written before the fresh test.
