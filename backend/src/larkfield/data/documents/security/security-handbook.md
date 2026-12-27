---
id: DOC-SEC-001
title: Handbook for the security and systems team
type: guide
folder: Security/Guides
label: security
author: Dominic Varga
created: 2025-09-29
updated: 2026-12-07
---

## Who this is for

This handbook is for the people who look after our systems. It describes how we work, so that a
colleague who comes back from a long vacation, or who starts with us next week, can take over
without calling anybody. Do not send it to other departments. It names things that an attacker
would love to know.

We are a small team. That means that nobody can be the only one who knows something. If you are,
write it down here.

## A normal week

On Monday, we read the overview of the logs and the list of failed backups. On Tuesday, we talk
about changes for the week. In the middle of the week we work on projects, and on Thursday the
changes go live. On Friday, we do not change anything. We tidy up, write things down and go home
on time.

Updates of the servers are installed in the window {{SEC-023}}. Whoever is on duty for that
weekend gets another day off, and actually takes it.

## Accounts

Every person has their own account. Shared accounts exist only where a device cannot do without
them, and each of them has an owner. When somebody changes teams, their old rights are removed
before the new ones are added. Otherwise people collect rights like keys on a ring.

Administrator accounts need a {{SEC-003}}. They are used in the console at {{SEC-002}}, where a
session ends after {{SEC-004}} without activity. Never use such an account for email or for
browsing.

Contractors get an account that ends with their contract. We learned this the hard way in the
incident that we call {{SEC-005}}, in which {{SEC-007}} was enough to get in. Since then, the
owner of the contract has to confirm every month that the person still works for us.

## The server room

The servers are in {{SEC-019}}. Every visit is written down. If you find the door open, close
it, stay there and call a colleague. Do not go in alone to have a look.

Cables have labels on both ends. If you find one without a label, it is your job to find out
where it goes, and you may curse the person who left it like that, as long as you check first
that it was not you.

## The network

The network is divided into parts, so that a problem in one of them does not reach the others.
The docks, the offices, the servers and the guests are kept apart. The rules between them are
kept in {{SEC-021}}. Each rule has a reason, an owner and a date on which we look at it again.

A change needs a second pair of eyes. This is true for small changes above all, because nobody
is careful with those. Write down how you will undo it, and stay for a while afterward to see
whether the phones start to ring.

## Laptops and scanners

All laptops are encrypted with {{SEC-029}}. If a laptop is lost, we lock it from a distance and
tell the person that it was right to call. Then we find out what was on it. In most cases, there
was nothing that should not have been there.

The scanners on the docks are old and robust, and they do not get along with modern software.
They live in their own part of the network and can only talk to the warehouse system. If
somebody asks you to let one of them reach the internet, the answer is no, and the reason is in
this paragraph.

## Backups

The backup runs every night from {{SEC-014}}. Copies are kept for {{SEC-015}}, one of them at
{{SEC-013}}. After an outage we want to be back within {{SEC-016}}, and we accept that up to
{{SEC-017}} of data may be lost.

These are goals and not wishes. Every quarter we choose a system at random and restore it. If it
takes longer than the goal, we find out why before we do anything else. The last test failed at
first because the password of the storage had been changed and nobody had told the backup. That
is what tests are for.

## Logs

Security logs are kept for {{SEC-026}}. They are sent to a separate place as they are written,
where nobody on our team can delete them, and that includes me. If you need to look at the logs
of a single person, there has to be a written request and a second person beside you.

Learn what normal looks like. Alarms help, but the strangest things were found by somebody who
said "that is odd" and kept looking.

## When something happens

Stay calm and start writing. The first line in the record is the time and what you saw. Then
call a colleague. Nobody works on an incident alone.

1. Decide who leads. The leader does not touch a keyboard.
1. Find out what is affected and separate it from the network. Do not switch it off.
1. Tell Ruben. Ruben tells the executive team.
1. Look for the way in before you close it, so that you know what you are closing.
1. Change every password that may be known.
1. Restore, check and only then connect again.
1. Tell people what happened, in words that they understand.

In August we needed {{SEC-009}} to contain the incident, and {{SEC-008}} were affected. That is
not bad for a team of our size. Most of the time was lost at the beginning, when several of us
looked at the same thing and nobody looked at the rest. That is why the leader comes first on
this list.

If the general danger rises, for example because other carriers are being attacked, we announce
{{SEC-030}}. In that case we work in shifts, install updates faster and postpone everything that
can wait.

## Tests by others

Once a year somebody from outside tries to break in. This year it was {{SEC-010}}, who finished
on {{SEC-011}}. Their most serious open finding is {{SEC-012}}. Findings are not an insult. We
pay for them. Each of them gets an owner and a date, and we look at the list every month until
it is empty.

We also test our own people with fake messages. In the last round, {{SEC-024}} clicked. We never
publish names, and we never make fun of anybody. A person who is ashamed will not call us the
next time, and that would be the real damage.

## Working with everybody else

To many colleagues, we are the people who say no. Try to say "yes, like this" instead. When
somebody goes around a rule, they usually had a job to do and we were in the way. Find out what
the job was.

Help the help desk. They hear about problems long before we do. If they tell you that several
people had the same strange message, drop what you are doing.

And please explain things without jargon. Nobody was ever convinced by an abbreviation.

## When you leave the team

Hand over your systems one by one and in person. Give back your token, your keys and your badge.
Your rights end on your last day, and please do not take that as a sign of mistrust. We will do
the same with each other, however long we have known one another.
