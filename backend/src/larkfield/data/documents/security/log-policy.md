---
id: DOC-SEC-007
title: What we log and how long we keep it
type: policy
folder: Security/Policies
label: security
author: Winona Estrella
created: 2026-03-30
updated: 2026-08-17
---

## What we keep

Logins, changes to rights, access to sensitive folders and everything that happens in the
administration console. We do not log what somebody types, and we do not read private messages.
If you hear a rumor that says otherwise, please send the person to me.

## For how long

Security logs are kept for {{SEC-026}}. The earlier period of {{SEC-026:before}} turned out to
be too short when we tried to find out how long an old account had been misused. Disks are
cheap, and not knowing is expensive.

## Who can see them

The security lead and the systems administrators. Anybody else who needs something from the logs
asks in writing and gives a reason. A manager who wants to know when an employee started work in
the morning will not get an answer from us. That is what conversations are for.

## Deleting

Old logs are deleted by a job that runs every night. It reports what it has removed. If the
report is missing in the morning, somebody has to look into it without delay. A job that fails
silently is worse than no job at all, as we know from experience.
