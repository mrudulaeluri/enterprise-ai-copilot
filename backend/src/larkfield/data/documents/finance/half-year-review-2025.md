---
id: DOC-FIN-015
title: Freight in the second half of 2025
type: report
folder: Finance/Reports
label: finance
author: Bettina Kowalczyk
created: 2026-01-26
updated: 2026-01-26
---

## What this review covers

The order system has been running since {{OPE-011}}, so this is the first review that is based
on complete data from it. It covers every order that was placed from July to December 2025. An
order counts in the month in which it was placed. Cancelled orders are taken out of all amounts.
Warehousing and contract services are not included, because they are billed in a different way.

In this half of the year, customers placed {{orders:2025-H2.orders}} orders. We billed
{{orders:2025-H2.billed}} for them. The freight itself came to {{orders:2025-H2.freight}} and
the fuel surcharge to {{orders:2025-H2.surcharge}}.

Please read the figures together with the comments. A table tells you what happened, and it
never tells you why. Where I am guessing about the reason, I say so.

## Month by month

| Month | Orders | Billed | Average order | Late |
| --- | --- | --- | --- | --- |
| July | {{orders:2025-07.orders}} | {{orders:2025-07.billed}} | {{orders:2025-07.average}} | {{orders:2025-07.late_share}} |
| August | {{orders:2025-08.orders}} | {{orders:2025-08.billed}} | {{orders:2025-08.average}} | {{orders:2025-08.late_share}} |
| September | {{orders:2025-09.orders}} | {{orders:2025-09.billed}} | {{orders:2025-09.average}} | {{orders:2025-09.late_share}} |
| October | {{orders:2025-10.orders}} | {{orders:2025-10.billed}} | {{orders:2025-10.average}} | {{orders:2025-10.late_share}} |
| November | {{orders:2025-11.orders}} | {{orders:2025-11.billed}} | {{orders:2025-11.average}} | {{orders:2025-11.late_share}} |
| December | {{orders:2025-12.orders}} | {{orders:2025-12.billed}} | {{orders:2025-12.average}} | {{orders:2025-12.late_share}} |

The number of orders goes up and down, but less than most people in the building believe.
Dispatch remembers the evenings on which the dock was full, and those are real. But over a whole
month they even out with the quiet mornings that nobody talks about.

The value of an average order hardly moves at all. That surprised me, because single shipments
differ so much. Over a whole month, the large and the small ones cancel each other out. If the
average ever does jump, I will look for a mistake in the data before I look for a reason.

## Service levels

Standard freight brought in {{orders:2025-H2.standard_billed}} from
{{orders:2025-H2.standard_orders}} orders. Express followed with
{{orders:2025-H2.express_billed}} from {{orders:2025-H2.express_orders}} orders, and economy
with {{orders:2025-H2.economy_billed}} from {{orders:2025-H2.economy_orders}}.

An express order was billed at {{orders:2025-H2.express_average}} on average, a standard order
at {{orders:2025-H2.standard_average}} and an economy order at
{{orders:2025-H2.economy_average}}. At first sight, express looks like the best business. In
practice it needs a truck that is ready to go at any moment, and such a truck often stands
still. That cost does not appear in the order system.

I would like us to look at express lane by lane in the coming months. On some roads we have
enough freight for a full truck every day. On others we send a tractor for a few pallets and
call it service.

## Large customers

Key accounts stood for {{orders:2025-H2.key_billed}}, or {{orders:2025-H2.key_share}} of the
billed amount. These were the leading names:

| Customer | Orders | Billed |
| --- | --- | --- |
| {{orders:2025-H2.key1_name}} | {{orders:2025-H2.key1_orders}} | {{orders:2025-H2.key1_billed}} |
| {{orders:2025-H2.key2_name}} | {{orders:2025-H2.key2_orders}} | {{orders:2025-H2.key2_billed}} |
| {{orders:2025-H2.key3_name}} | {{orders:2025-H2.key3_orders}} | {{orders:2025-H2.key3_billed}} |
| {{orders:2025-H2.key4_name}} | {{orders:2025-H2.key4_orders}} | {{orders:2025-H2.key4_billed}} |
| {{orders:2025-H2.key5_name}} | {{orders:2025-H2.key5_orders}} | {{orders:2025-H2.key5_billed}} |

All other customers together came to {{orders:2025-H2.standard_customer_billed}}. The largest of
them was {{orders:2025-H2.other1_name}}, with {{orders:2025-H2.other1_billed}}. Sales already
knows this and is thinking about an offer.

It is comfortable to have large customers, and it is dangerous. They pay on time, they plan
ahead, and they know exactly how much we need them. In every negotiation I have attended, they
mentioned it within the first few minutes. We should make sure that no single one of them can
keep us awake at night.

## What it cost to run

The trips cost {{orders:2025-H2.cost}}. That leaves a margin of {{orders:2025-H2.margin}}, or
{{orders:2025-H2.margin_share}} of the billed amount. From this margin we pay for terminals,
offices, insurance and everybody who does not drive.

The margin differs a lot from order to order. Some trips lose money. This is normal, and it is
not always wrong. A truck that has to come home anyway is better off with cheap freight than
with none. What we have to avoid is losing money on the way out and on the way back.

I looked at a sample of trips with a loss. Most of them had something in common: the pallet
count had been wrong when the order was taken. The customer said a few and meant many, or the
other way round. A second question on the phone would have been enough.

## Deliveries

Of {{orders:2025-H2.delivered}} deliveries, {{orders:2025-H2.late}} were late. That is
{{orders:2025-H2.late_share}}. The share was {{orders:2025-H2.economy_late_share}} for economy,
{{orders:2025-H2.standard_late_share}} for standard and {{orders:2025-H2.express_late_share}}
for express.

Late freight costs us more than the credit that we give. Somebody calls the customer, somebody
looks for the pallet and somebody writes a report. None of this shows up here. I have asked
support to note the time for a sample of cases, so that we can put a price on it in the next
review.

## Refunds

Customers sent us {{orders:2025-H2.refund_requests}} requests and asked for
{{orders:2025-H2.refund_asked}}. We approved {{orders:2025-H2.refund_approved}} of them and paid
back {{orders:2025-H2.refund_approved_amount}}. The most common reason was a late delivery, with
{{orders:2025-H2.refund_late_delivery}} requests. Damage was the reason for
{{orders:2025-H2.refund_damaged_freight}}.

In {{orders:2025-H2.refund_billing_error}} cases, the invoice was wrong. I have gone through all
of them in person. The causes were waiting times that had been typed twice, a liftgate that was
charged and never used, and an address that belonged to the wrong company. We will check
invoices with extra services before they are sent, starting with those that contain more than a
single one.

## Quality of the data

This is our first half-year with the new system, and it shows. In July, some orders were entered
with the wrong service level and corrected later. Dates are reliable from the start, since they
come from the scanners. The names of customers were cleaned up in autumn, after we had found
that several of them are very much alike.

What we still lack is the distance of each trip. Without it we cannot say what a mile earned,
only what it cost. The vehicles will report their mileage from this year on, and we will add it
as soon as we trust it.

## What we learned

The system does what we bought it for. We can answer in minutes what used to take days. That has
changed the questions, too. Managers used to ask how much. Now they ask why, and I like that
much better.

A few things should happen next, and I have talked about all of them with Desmond. We look at
express lane by lane. We check invoices with extra services. And we stop using the old
spreadsheets, which are still going around with different figures in them. If you own one of
those, please delete it. I will know if you do not, because sooner or later you will quote from
it in a meeting.

I would also like to thank the terminals. Nobody there was hired to enter data, and the quality
of what we have is their work. When a scan is missing, somebody on a dock usually fixes it in
the evening, long after the truck has gone, and nobody in the office ever finds out. I did find
out, because I was looking for the gaps.

## Questions

Come to my office or call me. If you find a mistake in here, I want to know about it, and you
will get the first slice of the next cake.

If you need the figures behind a table, I can send them to you in a file. Please do not type
them over by hand. That is how the old spreadsheets got their different figures in the first
place. The next review will cover the first half of 2026 and come out in July.
