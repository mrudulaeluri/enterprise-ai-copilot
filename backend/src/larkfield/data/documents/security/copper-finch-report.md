---
id: DOC-SEC-002
title: Report on the August incident
type: incident report
folder: Security/Incidents
label: security
author: Dominic Varga
created: 2026-09-07
updated: 2026-10-02
---

## Summary

On {{SEC-006}} we noticed logins to our systems that did not fit any pattern we know. We gave
the incident the name {{SEC-005}}. It was contained within {{SEC-009}}. No customer data left
the company as far as we can tell, and we have looked hard.

## What happened

The way in was {{SEC-007}}. A contractor had used the same password for our systems and for a
private service, and that service was broken into. The attacker tried the password with us, and
it worked.

## Extent

In total, {{SEC-008}} were touched. For most of them, that means that somebody looked up a name
in the directory. A handful were used to open files, and the owners of those files have been
told in person.

## What we did

We closed the contractor account, reset every account on the list and watched the network day
and night for a week. Winona rebuilt a server to be on the safe side, although nothing on it
looked wrong.

## What we change

Contractors get their own kind of account that expires with the contract. The second login step
now applies to them as well. And we will practice this again, because the first quarter of an
hour was slower than it should have been. Nobody was sure who had to make the decision.
