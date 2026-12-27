---
id: DOC-SEC-008
title: Keeping security logs
type: procedure
folder: Security/Procedures
label: security
author: Winona Estrella
created: 2025-05-19
updated: 2025-10-27
---

## How long

We keep security logs for {{SEC-026}} and then delete them. The period starts on the day on
which the entry was written. There are no exceptions for single systems, since nobody would
remember them.

## Where they go

All servers send their logs to a central place as they are written. A copy stays on the server
for a few days, in case the network fails. Never rely on that copy. The first thing that a
clever intruder does is to clean up behind them.

## Checking that it works

1. Open the overview every Monday morning.
1. Look for servers that have been silent since the last check.
1. Ask the owner of the server before you restart anything.
1. Write down what you found, even if everything was fine.

## Known gaps

The scanners on the docks do not send logs at all. The door system sends them late. Both are on
the list for next year. Until then, keep in mind that an empty log for these systems means that
we do not know, and not that nothing happened. If you find a gap that is not on this list, add
it and tell me, even if you think that I know.
