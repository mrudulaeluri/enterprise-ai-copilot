---
id: DOC-FIN-018
title: What each service level earns us
type: report
folder: Finance/Reports
label: finance
author: Elliot Prendergast
created: 2026-11-16
updated: 2026-11-16
---

## The question

Desmond asked a simple question in a meeting: which of our service levels do we actually make
money with? Nobody had a good answer, and I made the mistake of looking interested. This is what
I found out.

I used all orders since {{OPE-011}}, when the order system went live. The figures for the last
weeks may still change a little, because some of the freight is on the road. For the comparison
I use full quarters only, so this does not matter.

## What we sell

Economy promises delivery within {{OPE-001:0}}, standard within {{OPE-002:0}} and express within
{{OPE-003:0}}. The customer pays for the promise and not for the truck. Often all of them travel
in the same trailer. What differs is how long we may wait until that trailer is full.

This is the whole secret of our business. Time allows us to fill trailers. When we sell time, we
sell the thing that makes us efficient. So express has to be more expensive, even if the truck,
the driver and the road are the same.

## Orders by quarter

| Quarter | Economy | Standard | Express |
| --- | --- | --- | --- |
| Third of 2025 | {{orders:2025-Q3.economy_orders}} | {{orders:2025-Q3.standard_orders}} | {{orders:2025-Q3.express_orders}} |
| Fourth of 2025 | {{orders:2025-Q4.economy_orders}} | {{orders:2025-Q4.standard_orders}} | {{orders:2025-Q4.express_orders}} |
| First of 2026 | {{orders:2026-Q1.economy_orders}} | {{orders:2026-Q1.standard_orders}} | {{orders:2026-Q1.express_orders}} |
| Second of 2026 | {{orders:2026-Q2.economy_orders}} | {{orders:2026-Q2.standard_orders}} | {{orders:2026-Q2.express_orders}} |
| Third of 2026 | {{orders:2026-Q3.economy_orders}} | {{orders:2026-Q3.standard_orders}} | {{orders:2026-Q3.express_orders}} |

About half of our customers choose standard, and that has been so from the beginning. I asked
support why people choose what they choose. The answer was sobering. Most customers take
whatever is selected when the page opens. We have never thought about that page as a tool for
selling, and perhaps we should.

## Billed amounts by quarter

| Quarter | Economy | Standard | Express |
| --- | --- | --- | --- |
| Third of 2025 | {{orders:2025-Q3.economy_billed}} | {{orders:2025-Q3.standard_billed}} | {{orders:2025-Q3.express_billed}} |
| Fourth of 2025 | {{orders:2025-Q4.economy_billed}} | {{orders:2025-Q4.standard_billed}} | {{orders:2025-Q4.express_billed}} |
| First of 2026 | {{orders:2026-Q1.economy_billed}} | {{orders:2026-Q1.standard_billed}} | {{orders:2026-Q1.express_billed}} |
| Second of 2026 | {{orders:2026-Q2.economy_billed}} | {{orders:2026-Q2.standard_billed}} | {{orders:2026-Q2.express_billed}} |
| Third of 2026 | {{orders:2026-Q3.economy_billed}} | {{orders:2026-Q3.standard_billed}} | {{orders:2026-Q3.express_billed}} |

In the third quarter of 2026, an average economy order was billed at
{{orders:2026-Q3.economy_average}}, a standard order at {{orders:2026-Q3.standard_average}} and
an express order at {{orders:2026-Q3.express_average}}. So the price does rise with the speed.
Whether it rises enough is another matter.

## What is left over

In the third quarter of 2026, all orders together left a margin of {{orders:2026-Q3.margin}},
which is {{orders:2026-Q3.margin_share}} of what we billed. A year earlier it was
{{orders:2025-Q3.margin}}, or {{orders:2025-Q3.margin_share}}.

The system calculates the cost of an order with an average cost per mile, which stands at
{{FIN-023}}, and with the space that the freight takes up. This is fair to economy and standard.
It is too kind to express, because an express truck often leaves half empty, and nobody charges
the empty half to the order.

To correct for this, I rode along. I spent a week with the evening shift in Columbus and counted
the free places in every express trailer that left. It was cold, I was in the way, and I learned
more than I had in a month at my desk.

What I saw was this. On the lanes to Indianapolis and Pittsburgh, express trailers are well
filled, because standard freight is used to fill the gaps. On the longer lanes to the south they
are not. There, express does not earn its cost on most days.

## Being late

| Quarter | Economy | Standard | Express |
| --- | --- | --- | --- |
| First of 2026 | {{orders:2026-Q1.economy_late_share}} | {{orders:2026-Q1.standard_late_share}} | {{orders:2026-Q1.express_late_share}} |
| Second of 2026 | {{orders:2026-Q2.economy_late_share}} | {{orders:2026-Q2.standard_late_share}} | {{orders:2026-Q2.express_late_share}} |
| Third of 2026 | {{orders:2026-Q3.economy_late_share}} | {{orders:2026-Q3.standard_late_share}} | {{orders:2026-Q3.express_late_share}} |

A late economy pallet annoys somebody. A late express pallet can stop a production line. The
customer remembers that for years. Even where the shares in the table are close, the damage is
not the same.

Support tells me that express customers rarely ask for a refund when something goes wrong. They
simply order from somebody else the next time. This is why I do not trust the refund figures as
a measure of satisfaction. The most disappointed customers are the ones we no longer hear from.

## What competitors do

I called some of them and pretended to be a customer, which was legal and slightly embarrassing.
Most of them offer the same levels under different names. One asks for the day on which the
freight is needed and then suggests the cheapest way to get it there. I liked that. It is what a
good dispatcher does on the phone.

## Recommendations

Keep all of our service levels. Each of them has a job. Economy fills trailers, standard pays
the bills, and express brings in customers who later use the others.

Change the prices for express on the long lanes to the south. Either it pays for the empty space
or we stop offering it there. The price increase planned for January 2027 would be a good
moment, as customers will be reading our price list anyway.

Ask customers when they need the freight, before we ask which service they want. The portal
could do this with a single field. We would sell less express to people who do not need it, and
more to those who do.

Count free places in every trailer that leaves. The scanners could do it. Then the next person
who asks this question will not have to stand on a dock for a week, although I would recommend
it to everybody in finance.

Teach the reasons and not only the prices. A new colleague in sales told me that express is "the
good one" and economy "the bad one". As long as we talk like that among ourselves, we should not
be surprised when customers pay for speed that they do not need.

## How sure I am

The order counts and the billed amounts are exact. They come from the system, and I have checked
them against the invoices of a single week, line by line, without finding a difference.

The margins are less certain. They rest on the average cost of a mile, and an average hides a
lot. A van in the city, a tractor on the interstate and a chilled trailer in August do not cost
the same. For the comparison between quarters this does not matter, since the mistake is the
same every time. For the comparison between service levels it does.

My count on the dock is the weakest part. It was a single week in autumn, at a single terminal,
and people load more carefully when somebody from finance stands next to them with a clipboard.
I would treat it as a hint and not as proof.

## What I would ask dispatch

Is there a lane on which you would drop express tomorrow if it were up to you? Which customers
call for express and are not in a hurry when the truck arrives? And how often do you hold an
express trailer back, against the rule, because a few more pallets are on their way? I will not
tell anybody who said what. The answers would be worth more than another table.

## Open points

I did not look at the return trips. They matter, because a trailer that goes south has to come
back. I also left out special agreements with large customers, since they blur the picture. Both
would be worth a review of their own, and I will try to look less interested the next time
somebody asks.
