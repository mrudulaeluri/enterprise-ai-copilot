---
id: DOC-SEC-003
title: Rules for administrator accounts
type: policy
folder: Security/Policies
label: security
author: Dominic Varga
created: 2026-03-30
updated: 2026-09-14
---

## Who has one

Only people who look after systems have an administrator account, and they use it only for that.
For email and everything else, they have a normal account like everybody else. Reading your mail
as an administrator is like carrying the master key to lunch.

## Passphrase and session

Each administrator account needs a {{SEC-003}}. Sessions end after {{SEC-004}} without activity.
That is shorter than the {{SEC-004:before}} we had before, and yes, it is annoying. We measured
how often an open session stood on an empty desk, and that settled the matter.

## The console

Administration happens in the console at {{SEC-002}}. It can be reached from inside the company
network and through the VPN, and from nowhere else. Do not create a bookmark on a private
device.

## The emergency account

There is one account for the day on which nothing else works. We do not write its name down
here. Its password lies in a sealed envelope. If you open the envelope, call Ruben, use the
account, write down what you did and change the password afterward. We check the seal once a
month.

## Leaving the team

Administrator rights end on the last day in the role, and not at some point after it.
