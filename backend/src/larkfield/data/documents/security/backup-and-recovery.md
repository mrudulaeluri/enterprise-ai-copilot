---
id: DOC-SEC-009
title: Backups and how to restore them
type: procedure
folder: Security/Procedures
label: security
author: Winona Estrella
created: 2025-12-08
updated: 2026-10-12
---

## What is saved

All business systems are backed up every night from {{SEC-014}}. The backups are kept for
{{SEC-015}}. Private folders on laptops are not included. If it matters, it belongs on the
shared drive.

## Where the copies are

One copy stays in the server room, so that we can restore quickly. Another goes to {{SEC-013}},
far enough away that the same storm cannot hit both. The transfer is encrypted, and the key is
not stored with the backup.

## Our goals after an outage

Systems should be running again within {{SEC-016}}. We accept a loss of data of no more than
{{SEC-017}}. These goals apply to the order system first, then to the warehouse system and then
to everything else.

## Restoring

1. Decide who leads and who writes things down.
1. Find out what is broken before you restore anything.
1. Restore to a separate place and look at the data.
1. Let somebody from the department confirm that it looks right.
1. Switch over and tell everybody.

## Practice

We restore a system every quarter, picked at random. A backup that has never been restored is
only a hope.
