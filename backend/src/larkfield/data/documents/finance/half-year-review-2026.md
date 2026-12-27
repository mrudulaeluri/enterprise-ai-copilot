---
id: DOC-FIN-016
title: Freight in the first half of 2026
type: report
folder: Finance/Reports
label: finance
author: Elliot Prendergast
created: 2026-07-27
updated: 2026-07-27
---

## Summary

From January to June 2026, customers placed {{orders:2026-H1.orders}} orders, and we billed
{{orders:2026-H1.billed}} for them. In the half-year before, it was {{orders:2025-H2.billed}}
from {{orders:2025-H2.orders}} orders. The margin on the trips was {{orders:2026-H1.margin}},
compared with {{orders:2025-H2.margin}}.

I have taken over this review from Bettina and kept her structure, so that you can put the
reports side by side. As before, it covers freight from the order system and nothing else.
Orders count in the month in which they were placed, and cancelled orders are left out.

## The first quarter

Winter was mild for a long time and then not mild at all. In the first quarter we billed
{{orders:2026-Q1.billed}} for {{orders:2026-Q1.orders}} orders, and
{{orders:2026-Q1.late_share}} of the deliveries were late.

| Month | Orders | Billed | Margin | Late |
| --- | --- | --- | --- | --- |
| January | {{orders:2026-01.orders}} | {{orders:2026-01.billed}} | {{orders:2026-01.margin}} | {{orders:2026-01.late_share}} |
| February | {{orders:2026-02.orders}} | {{orders:2026-02.billed}} | {{orders:2026-02.margin}} | {{orders:2026-02.late_share}} |
| March | {{orders:2026-03.orders}} | {{orders:2026-03.billed}} | {{orders:2026-03.margin}} | {{orders:2026-03.late_share}} |

February is a short month, and it always looks worse than it was. Whoever compares it with
January should divide by the number of working days first. I did, and the difference nearly
disappears.

In March, the terminal in Toledo opened. Its orders are part of these figures, but the order
system does not show which terminal handled them. That is a gap. I have asked for a new field.
Until we have it, every statement about the effect of Toledo on revenue is an estimate,
including mine.

## The second quarter

Spring brought more freight from garden centers, builders and everybody else who works outdoors.
We billed {{orders:2026-Q2.billed}} for {{orders:2026-Q2.orders}} orders.
{{orders:2026-Q2.late_share}} of the deliveries were late.

| Month | Orders | Billed | Margin | Late |
| --- | --- | --- | --- | --- |
| April | {{orders:2026-04.orders}} | {{orders:2026-04.billed}} | {{orders:2026-04.margin}} | {{orders:2026-04.late_share}} |
| May | {{orders:2026-05.orders}} | {{orders:2026-05.billed}} | {{orders:2026-05.margin}} | {{orders:2026-05.late_share}} |
| June | {{orders:2026-06.orders}} | {{orders:2026-06.billed}} | {{orders:2026-06.margin}} | {{orders:2026-06.late_share}} |

Drivers have been earning more since April. The order system calculates the cost of a trip with
an average, so the raise reaches these figures only slowly. You should therefore expect the
margin to look a little better here than it does in the books. The books are right.

## How customers order

Standard freight came to {{orders:2026-H1.standard_billed}}, express to
{{orders:2026-H1.express_billed}} and economy to {{orders:2026-H1.economy_billed}}. I looked for
a shift between the service levels and did not find one. Customers seem to choose once and then
stay with it, whether or not it still fits.

I also compared the average order. Economy came to {{orders:2026-H1.economy_average}}, standard
to {{orders:2026-H1.standard_average}} and express to {{orders:2026-H1.express_average}}. We
have never laid these averages side by side for a customer. For some of them, the faster service
would be well worth the difference, and nobody has ever told them so.

That might be an opportunity. A customer who has been ordering express out of habit could save
money with standard, and we could plan better. It sounds odd to suggest a cheaper product. But
the customers whom we have advised honestly are the ones who stay.

Of all orders, {{orders:2026-H1.cancelled}} were cancelled. We do not ask why. I think that we
should, since a cancellation is the only moment at which a customer tells us that something is
wrong before it has happened.

## Key accounts

The key accounts were billed {{orders:2026-H1.key_billed}} and made up
{{orders:2026-H1.key_share}} of the total. In the previous half-year, their share was
{{orders:2025-H2.key_share}}.

| Rank | Customer | Orders | Billed |
| --- | --- | --- | --- |
| First | {{orders:2026-H1.key1_name}} | {{orders:2026-H1.key1_orders}} | {{orders:2026-H1.key1_billed}} |
| Second | {{orders:2026-H1.key2_name}} | {{orders:2026-H1.key2_orders}} | {{orders:2026-H1.key2_billed}} |
| Third | {{orders:2026-H1.key3_name}} | {{orders:2026-H1.key3_orders}} | {{orders:2026-H1.key3_billed}} |
| Fourth | {{orders:2026-H1.key4_name}} | {{orders:2026-H1.key4_orders}} | {{orders:2026-H1.key4_billed}} |
| Last | {{orders:2026-H1.key12_name}} | {{orders:2026-H1.key12_orders}} | {{orders:2026-H1.key12_billed}} |

Among the other customers, {{orders:2026-H1.other1_name}} was in front with
{{orders:2026-H1.other1_billed}}, followed by {{orders:2026-H1.other2_name}} with
{{orders:2026-H1.other2_billed}}. Neither of them has a contract with us beyond the general
terms.

A word on names. We have customers whose names differ by a letter or so. In this review I have
checked each of them by hand. If you use the figures for a visit, please check the city as well.
It would be embarrassing to congratulate the wrong company on a record.

## Punctuality

We made {{orders:2026-H1.delivered}} deliveries, and {{orders:2026-H1.on_time_share}} of them
were on time. The goal is {{OPE-006}}. Express was late in {{orders:2026-H1.express_late_share}}
of the cases, standard in {{orders:2026-H1.standard_late_share}} and economy in
{{orders:2026-H1.economy_late_share}}.

People expect economy to be far more reliable than the others, because it has the most time. The
shares do not support that. Economy freight waits for a free place, and whatever waits can be
forgotten. The terminals have started to mark economy pallets that are close to their promise.
It would be interesting to see whether that helps.

## Refunds

There were {{orders:2026-H1.refund_requests}} requests for {{orders:2026-H1.refund_asked}} in
total. We approved {{orders:2026-H1.refund_approved}} and paid
{{orders:2026-H1.refund_approved_amount}}. We rejected {{orders:2026-H1.refund_rejected}}.

Because of late deliveries, customers sent us {{orders:2026-H1.refund_late_delivery}} requests.
Damage was the reason for {{orders:2026-H1.refund_damaged_freight}}, and missing freight for
{{orders:2026-H1.refund_missing_freight}}. Mistakes on invoices led to
{{orders:2026-H1.refund_billing_error}} requests. Bettina's check of invoices with extra
services began in March, so its effect will only become visible in the next review.

I matched refunds with orders to find out whether some customers ask more often than others. A
handful do. In every case that I looked at, they had good reasons. So the answer is not to be
stricter with them. The answer is to find out what we keep getting wrong on their routes.

## The surcharge

Customers paid {{orders:2026-H1.surcharge}} in fuel surcharges. The rate was raised on the first
of July, after the period of this review. Orders that were placed before that day keep the old
rate, even if the freight was delivered in July. If somebody complains about an invoice from
June with the new rate on it, they are right, and I would like to know about it.

## What I would do

Ask customers why they cancel. A single question in the portal is enough.

Add the terminal to every order, so that we can say something reliable about Toledo.

Talk with the largest customers who have no contract, before somebody else does.

And please, let us agree on a single definition of revenue. Sales counts orders when they are
placed, dispatch when they leave and the books when they are paid. Every one of these is
sensible, and together they are the reason for most of our arguments.

Finally, let us look at the calendar together. Sales plans campaigns, the workshop plans repairs
and the People team plans training, and all of them like the same quiet weeks. A shared page
with the busy times would cost nothing. I have started one, and so far I am its only reader.

## About the method

All amounts were rounded to full dollars at the very end. The shares were calculated from the
exact amounts. If you add up a column by hand, you may be off by a dollar. I ran everything a
second time from an empty sheet and arrived at the same result, which was a relief, since I had
bet a lunch on it.

If you would like to have the figures for a single month, a single customer or a single service
level, tell me what you want to find out and not only what you want to see. In half of the
cases, there is a better figure for the question than the one that was asked for. The next
review covers the second half of the year. It will be written in January, when the last trucks
of December have arrived and the refunds for them have been decided.
