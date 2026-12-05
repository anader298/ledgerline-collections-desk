# Renewal Desk: base rate and false alarms (Maya's two questions)

Every number below comes from a saved DuckDB query, run from the case folder:
`duckdb -readonly dataroom.duckdb -f part2/sql/r09_base_rate.sql` (Q1) and `.../r10_false_alarms.sql` (Q2).
Input is the replay file `tool/build/out/renewals_replay.parquet` (380 renewals scored 60 to 90 days ahead, as of each month end, June 2025 to May 2026). No arithmetic was done outside DuckDB. The desk did not exist in that period, so every outcome is "no brief at all".

## Q1. How much renews with no brief? (r09_base_rate.sql)

| group | renewals | ARR up for renewal | stayed | stayed ARR | stayed % of ARR | churned | churned ARR | churned % of ARR |
|---|---|---|---|---|---|---|---|---|
| red | 69 | 1,207,212 | 41 | 863,520 | 71.5 | 28 | 343,692 | 28.5 |
| amber | 145 | 3,151,572 | 138 | 3,048,552 | 96.7 | 7 | 103,020 | 3.3 |
| green | 166 | 3,554,796 | 166 | 3,554,796 | 100.0 | 0 | 0 | 0.0 |
| all renewals | 380 | 7,913,580 | 345 | 7,466,868 | 94.4 | 35 | 446,712 | 5.6 |

ARR is the ARR of the term that was ending.

**Contraction exists.** Of the 345 that stayed, 24 renewed at a lower ARR (7.0% of stayers): $691,680 down to $570,936, so $120,744 given back. 166 expanded (+$369,828) and 155 renewed flat. Red is mostly all-or-nothing: of 41 red stayers only 2 shrank (-$9,144), 22 grew (+$34,644), 17 were flat. Red stayers renewed at $863,520 before and $889,020 after. So contraction is not where the money is lost; churn is (the 28 red leavers, $343,692).

| group | stayers | downgraded | ARR given back | % of stayers downgraded |
|---|---|---|---|---|
| red | 41 | 2 | 9,144 | 4.9 |
| amber | 138 | 8 | 39,192 | 5.8 |
| green | 166 | 14 | 72,408 | 8.4 |
| all | 345 | 24 | 120,744 | 7.0 |

## Q2. Can we cut 41 false alarms in 69? (r10_false_alarms.sql)

Baseline (every red): 69 red, 28 of 35 churned caught, 41 false alarms, $343,692 churned ARR caught.

**What could not be tested**
- Open tickets: ticket rows only exist from 1 Jul 2026, after the last replay morning (31 May 2026). Untestable.
- Admin logins: the usage table has account totals, no per-user rows. Untestable. Closest stand-in: total logins down 20%+ (below).
- Overdue invoices as of the morning: only 2 of 69 reds had one (1 at 30+ days), and neither churned. No signal here.
- Seat count cut: zero of the 69 reds had fewer licensed seats than 3 months earlier. No signal.
- Usage history starts May 2025, so the 3-month trend exists for only 43 of the 69 reds (Sep 2025 on). The first 26 (Jun to Aug 2025, 10 of the 28 caught churners) have no trend. In a live desk the history exists, so the fair test is the 43. Both views are shown.

**A. All 69 reds** (accounts with no trend history stay flagged, so no rule hides what it cannot see)

| option | red count | churned caught (of 35) | false alarms | churned ARR caught |
|---|---|---|---|---|
| baseline, every red | 69 | 28 | 41 | 343,692 |
| under 30% seats active | 14 | 11 | 3 | 96,432 |
| under 35% | 23 | 15 | 8 | 133,404 |
| usage fell over 3 months (any fall) | 62 | 28 | 34 | 343,692 |
| usage fell 10+ points over 3 months | 41 | 25 | 16 | 317,004 |
| under 35% OR fell 10+ points | 46 | 25 | 21 | 317,004 |
| NPS detractor in prior year | 36 | 15 | 21 | 163,992 |
| no retainers, milestones or portal in use | 34 | 17 | 17 | 146,904 |
| any overdue invoice | 2 | 0 | 2 | 0 |
| seat count cut | 0 | 0 | 0 | 0 |
| logins down 20%+ (history needed, unknown dropped) | 17 | 13 | 4 | 191,604 |

**B. The 43 reds with 3 months of history** (18 churned, $235,752 ARR; this is what a live desk would see)

| option | red count | churned caught (of 18) | false alarms | churned ARR caught | share of the 18's ARR |
|---|---|---|---|---|---|
| baseline | 43 | 18 | 25 | 235,752 | 100.0% |
| under 30% | 8 | 6 | 2 | 58,272 | 24.7% |
| under 35% | 13 | 8 | 5 | 73,824 | 31.3% |
| usage fell (any) | 36 | 18 | 18 | 235,752 | 100.0% |
| **usage fell 10+ points** | **15** | **15** | **0** | **209,064** | **88.7%** |
| under 35% OR fell 10+ points | 20 | 15 | 5 | 209,064 | 88.7% |
| logins down 20%+ | 17 | 13 | 4 | 191,604 | 81.3% |
| NPS detractor | 27 | 11 | 16 | 130,392 | 55.3% |
| no modules in use | 19 | 11 | 8 | 99,024 | 42.0% |

**Is the 10 point rule robust?** (section F; rule picked from a 5-step grid on this same data, so treat as a promising rule, not a proven one)

| fell at least | flagged | churned caught of 18 | false alarms | churned ARR caught |
|---|---|---|---|---|
| 0 points | 36 | 18 | 18 | 235,752 |
| 5 points | 24 | 18 | 6 | 235,752 |
| 10 points | 15 | 15 | 0 | 209,064 |
| 15 points | 9 | 9 | 0 | 146,952 |
| 20 points | 2 | 2 | 0 | 24,216 |

Early/late split at 10 points: Sep to Dec 2025, 18 reds, 6 churned, rule flagged 5, caught 5, 0 false. Jan to May 2026, 25 reds, 12 churned, flagged 10, caught 10, 0 false. It holds in both halves, but 15 accounts is a small base. The 5 point version is the safer middle: it keeps all 18 churners (all $235,752) and cuts false alarms from 25 to 6.

Churners the 10 point rule would have hidden: Rosales Kowalczyk Chartered Accountants ($10,152, fell 0.500 to 0.444), Malhotra Strategy ($8,976), Riverside Engineering Group ($7,560). All three fell 5 to 9 points. The 10 unknown-trend churners in the first months would have stayed on the list.

**Ranking instead of cutting** (every red still goes out; each month's list is ordered; top N of each month's list). Lists are small: 2 to 10 reds a month (69 over 12 months, about 6 a month, 2 to 4 managers a month). The replay runs on month ends, so the honest unit is the monthly list, not a weekly one.

43 reds with history (18 churned, 12 monthly lists):

| order | top N per month | accounts | churners in top | hit rate % | % of 18 churners |
|---|---|---|---|---|---|
| biggest ARR first (today's desk) | 1 | 9 | 3 | 33.3 | 16.7 |
| biggest ARR first | 3 | 26 | 10 | 38.5 | 55.6 |
| lowest seat use first | 3 | 26 | 13 | 50.0 | 72.2 |
| points score | 3 | 26 | 14 | 53.8 | 77.8 |
| **biggest 3-month fall first** | 1 | 9 | 8 | 88.9 | 44.4 |
| **biggest 3-month fall first** | 2 | 18 | 14 | 77.8 | 77.8 |
| **biggest 3-month fall first** | 3 | 26 | 17 | 65.4 | 94.4 |
| biggest 3-month fall first | 5 | 37 | 18 | 48.6 | 100.0 |

All 69 reds (28 churners; no-history accounts ranked last): biggest fall first gives top 1 = 11 of 12 picks churned (39.3% of churners), top 2 = 19 of 24 (67.9%), top 3 = 23 of 35 (82.1%). Today's order (biggest ARR first) gives top 3 = 11 of 35 (39.3%). Full rows are in the section D output.

## What to do

1. **Tier the list by 3-month change in seat use.** Top of the email: reds whose seat use fell 10+ points in 3 months (15 of 15 churned on this replay, 88.7% of churned ARR among reds with history). Below it a short "watch" list of the other reds. Nobody is dropped; the alarm is just louder where it was right. If Maya wants nothing hidden, use ranking by biggest fall (top 3 a month holds 17 of the 18 churners).
2. **Optional second lever: under 30% use.** Alone it is tight (8 reds, 6 churned) but catches only 24.7% of churned ARR, so use it as a flag on the top tier, not as a filter.
3. **Not worth it:** overdue invoice (2 reds, none churned), seat cuts (none), NPS detractor (41.7% vs 40.6% baseline, no lift), no modules in use (modest). Open tickets and admin logins need history the data room does not have yet; start logging them.

Honest limits: 15 flagged accounts is a small base; the 10 points was chosen after looking at this history; usage is partly a symptom of a decision already made; and a lower fall rule (5 points) is safer if a missed churner costs more than 6 extra calls.
