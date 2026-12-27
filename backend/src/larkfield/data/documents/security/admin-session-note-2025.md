---
id: DOC-SEC-004
title: Session length on the console
type: memo
folder: Security/Memos
label: security
author: Winona Estrella
created: 2025-07-21
updated: 2025-07-21
status: superseded
superseded_by: DOC-SEC-003
---

## What changed

The administration console now logs you out when you stop using it. This happens after
{{SEC-004}} without any activity. Until now a session could stay open for the whole day, and
some of them did, including one of mine.

## What you will notice

Save your work before you walk away. Changes that were not saved are lost when the session ends.
The console shows a warning in the corner shortly before, but it is small and easy to miss. I
have asked for a larger one.

## Why we did it

Last month somebody from another department sat down at a free desk and found the console open.
They were kind enough to tell us. The next person might not be, and with administrator rights a
curious click can take down a terminal for a morning.

## If it gets in your way

Tell me about the task that is interrupted and not only that you are annoyed. If a long job
needs the console to stay open, there is usually a better way to run it. I will gladly help you
to set it up as a scheduled task instead. Most of them take minutes.
