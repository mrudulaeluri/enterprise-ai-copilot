# Answers

`make ask` uses the [agent](agent.md), which chooses its tools itself. This document is about the older
and simpler way, which stays for comparison, and about what both share: the form of an answer, the cost and the
cache.

`make ask ROLE=intern WAY=simple Q="How long may freight stay on the dock?"` searches the index as that role,
sends the 5 closest chunks to a language model and prints an answer with its sources. The model
never gets a text that the role may not read, see [permissions.md](permissions.md).

There are two systems, with the same prompt, model and number of chunks:

| System | Search | Code in `backend/evaluation` |
| --- | --- | --- |
| `naive` | ignores who is asking | `naive_answer.py` |
| `permissions` | only what the role may read | `permissions_answer.py` |

**The naive baseline is only for comparison.** `make eval SYSTEM=naive` and
`make eval SYSTEM=permissions` measure them. The folder is not installed and not part of any
image, so the API cannot import either of them. Tests check this.

## How an answer is made

1. The passages are numbered, and each one shows its title, heading, date and status.
   "Today" is December 15, 2026, the day on which Larkfield's data ends.
2. The model replies with JSON that follows a schema: whether it can answer, and a list of
   claims with the numbers of the passages that support them.
3. The code matches every number to a chunk. A number that no passage has stays in the result
   and is marked as invalid.

The result also has the exact messages that were sent, the model, the thinking setting, the
tokens and the cost. The prompt is in `backend/src/copilot/answers.py`.

## Model

The default is `claude-haiku-5-5` with thinking turned off. `COPILOT_MODEL` and
`COPILOT_THINKING` change it. Claude Sonnet 5.6 cannot turn thinking off, so it needs
`COPILOT_THINKING=adaptive`.

`copilot.model_client` defines what the project needs from a model, and
`copilot.anthropic_client` implements it with the official SDK. Another provider can be a second
implementation. Refusals and replies that hit the token limit are results of their own.
Timeouts, rate limits, overload and rejected requests are errors of their own. Only trouble that
may pass is retried, at most twice.

## Costs

Every call goes through `copilot.metered_model`:

- **Budgets.** Before each attempt, the highest cost that it could have is added to what is
  already spent. If that passes $0.25 for the run or $10 in total, the call is not made.
  `COPILOT_RUN_BUDGET_USD` and `COPILOT_TOTAL_BUDGET_USD` change the limits.
- **Cache.** An identical request gets the saved reply and costs nothing.
- **Record.** Each attempt is written to `.model-calls/calls.sqlite3` with its purpose, model,
  tokens, cost and duration. If it is unknown whether a call was billed, for example after a
  timeout, the highest possible cost is counted.

`make costs` shows the totals by day, purpose and model. Git ignores `.model-calls`, and
`make reset` does not touch it. Deleting it also resets the total budget.

The prices are in `backend/src/copilot/pricing.py`, with a link to the official page and the day
on which they were checked. A model without a price is refused.

## The API key

Only `make ask`, `make eval` and the comparison of the judges need a key. They read `COPILOT_ANTHROPIC_API_KEY` from `.env`. No container and
no CI job gets it, and the tests never call a real model.
