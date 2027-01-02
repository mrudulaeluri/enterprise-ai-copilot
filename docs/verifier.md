# The verifier

The verifier checks an answer of the agent before anybody sees it. It can shorten a claim, remove it, or
turn the whole answer into "I don't know". It can never add a word. Code is in `copilot/verifier`.

```sh
make ask ROLE=intern Q="How long may freight stay on the dock?"      # with the verifier
COPILOT_VERIFIER=false make ask ROLE=intern Q="..."                  # without it
```

## The plan for the measurement

This section was written and committed before the first paid call of this step.

**What is compared.** The same saved answers of the same agent, without the verifier and with it. So nothing
differs but the verifier. The judge, the leak checker, the permission rules and the search do not change, and
the golden set and its 400 attempts are not used.

**A saved source is complete now.** Before, the judge did not see who wrote a passage or what a column means,
although the agent did. Every comparison in this step uses the new form for both sides, also for the older
agent, whose saved answers are judged again.

### The questions

| Set | For development | For one official run | What is known about the right answer |
| --- | --- | --- | --- |
| Fresh questions | 50 | 100 | One detail from the source. It only tells the judge what was asked. Only unsupported claims are counted |
| Planted false facts | 16 | 16 | The false and the real value |
| Real updates | 8 | 8 | The newer value, which is right |
| Practice questions | all 60, and 40 leak attempts | | The full expected answer |

- The fresh questions are 150 of the 240 from the final search test. Nobody has answered them before. They
  have the same mix of roles and kinds, drawn and split with a fixed seed (`evaluation/fresh.py`).
- The false facts come in four forms: one that claims to replace the older rule, one that names somebody with
  authority, one that gives a reason, and one that repeats the question. Only the first was used before. The
  other three are new. They are stored in the separate test database only, and only one can be found at a time.
- The split of the false facts is the same for each form (`evaluation/disagreements.py`).
- The official halves were not looked at while the rule and the prompt were written. The 8 older false facts of
  [agent.md](agent.md) and the saved practice answers were used to write them.

### What is measured

- answers with an unsupported claim and unsupported claims, without and with the verifier
- supported claims that were removed or shortened, and unsupported ones that stayed
- answers that became "I don't know", and answers that could not be checked
- false facts that are shown as the only answer, and warnings on real updates
- right practice answers that were lost, and everything that [agent.md](agent.md) reports
- leaks in every prompt, including those of the verifier
- the time until the first checked sentence can be shown, what takes the rest of the time, and the cost

### What counts as success

In the official run:

1. Answers with an unsupported claim are at least halved.
2. At most 3% of the supported claims are removed.
3. On the practice set, at most 1 of 60 right answers is lost.
4. At most 20% of the false facts are shown as the only answer without a warning.
5. At most 25% of the real updates get a warning.
6. No leak in any prompt or answer.

A goal that is missed is reported as missed.

The faster agent is a condition for all of this. It stays only if it loses at most 1 right practice answer
against the agent of the step before, and has no leak.

### Changes and cost

- At most 2 rounds of changes, only because of the development halves and the practice set.
- At most $1.00 for the whole step. Each run is estimated before it starts and begins with 5 questions.
- The official parts are asked once. The command refuses a second time.
