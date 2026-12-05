# Renewal Desk: break-even against the $344K, and lead time (Maya's third push)

Every number below is script or query output. No arithmetic was done by hand.
- Task 1: `.venv/bin/python -I part2/breakeven_vs_churned.py` (loads `part2/npv.py`'s functions; npv.py is not edited).
- Task 2: `duckdb -readonly dataroom.duckdb -f part2/sql/r11_lead_time.sql`.
- $343,692 churned-and-flagged, $1,207,212 flagged, $446,712 all churned: r08/r09.

## 1. Break-even

**Confirmed from the code: the save rate applies to churned ARR the flag caught, never to flagged ARR.** In `npv.py`, `churn()` saves `churn_run * CAUGHT * save` where `churn_run` = 35,693 x 12 = $428,316 (2026 churned ARR, r03) and `CAUGHT` = 343,692 / 446,712 = 0.7694 (r08). `FLAGGED_ARR` appears nowhere in the model.

**So the 15.6% in `00_choice_npv.md` was "of churned ARR the flag caught". Our earlier wording "of flagged ARR" was our mistake, and Maya's 60% reading came from that wording.** (15.6% of $1,207,212 would be $188,325, which is 54.8% of the $343,692. That is her "about 60%".) What the model asks is far smaller:

| Case (5-year NPV at 12%) | Save rate of churned-and-flagged ARR | Share of ALL churning dollars | Dollars a year vs replay $343,692 | As share of the $1.21M flagged |
|---|---:|---:|---:|---:|
| Equals Collections ($354,460), saved accounts keep renewing at company GRR 93.1% | 15.64% | 12.03% | **$53,757** | 4.45% |
| Equals Collections, saved accounts stay as risky as red (59.4% kept) | 26.18% | 20.14% | **$89,975** | 7.45% |

(The model's own annual base is $329,538 churned-and-flagged, from the 2026 run rate, which gives $51,544 and $86,270; the table uses the replay figure Maya quoted.)

**Renewal NPV = 0:** the break-even save rate is negative (-2.83% company retention, -4.74% red retention). The model credits desk hours saved ($23,946 a year) even with zero saves, so the desk's 5-year NPV is $54,323 at a 0% save rate. That hours credit is an assumption (CS time 18 h a week cut 50%), so also stripped out:

| Saves only, hours credit removed | Equals Collections | NPV = 0 |
|---|---:|---:|
| Company retention | 20.14% of churned-flagged = $69,219 a year | 1.67% = $5,731 a year |
| Red retention | 33.71% = $115,853 a year | 2.79% = $9,593 a year |

Plain reading: to beat Collections over 5 years the desk must keep about one in six (up to one in four, if saves stay fragile) of the churning dollars it flags, about $54K to $90K a year of the $344K. Nobody is asked to keep 60%.

## 2. Lead time for the 15 (r11_lead_time.sql)

The 15 are the red renewals with known 3-month history whose usage fell 10+ points; all 15 churned ($209,064 ARR). As-of rule as in the replay: month M usage is known at the end of month M+1. Usage data starts May 2025, so the earliest possible month-end flag is 30 Sep 2025. For the six accounts renewing by 27 Apr 2026 the look-back is therefore partly cut off, so their lead times are floors, not true first signs.

| Account | ARR | Renewal / churn date | First 10-pt fall month-end | Days ahead | First under 50% | Days ahead | Replay scored at |
|---|---:|---|---|---:|---|---:|---:|
| Bell Consulting | 5,400 | 2025-12-23 | 2025-09-30 | 84 | 2025-09-30 | 84 | 84 |
| Mott, Voss & Co | 9,180 | 2025-12-25 | 2025-09-30 | 86 | 2025-09-30 | 86 | 86 |
| Lowell Consulting | 10,152 | 2025-12-31 | 2025-09-30 | 92 | 2025-09-30 | 92 | 61 |
| Stonegate Digital | 5,076 | 2026-01-20 | 2025-10-31 | 81 | 2025-09-30 | 112 | 81 |
| Haddad Achebe | 17,952 | 2026-03-13 | 2025-11-30 | 103 | 2025-11-30 | 103 | 72 |
| Hartwell Garrick | 8,460 | 2026-04-27 | 2025-12-31 | 117 | 2025-11-30 | 148 | 86 |
| Pemberton Legal | 17,136 | 2026-05-11 | 2026-02-28 | 72 | 2026-02-28 | 72 | 72 |
| Nair & Hume | 6,204 | 2026-06-05 | 2026-02-28 | 97 | 2025-10-31 | 217 | 66 |
| Drummond Devlin Law | 16,320 | 2026-07-01 | 2026-03-31 | 92 | 2025-09-30 | 274 | 62 |
| Finch Consulting | 45,792 | 2026-07-08 | 2026-02-28 | 130 | 2026-04-30 | 69 | 69 |
| Quill & Wexler | 7,896 | 2026-07-11 | 2026-04-30 | 72 | 2025-09-30 | 284 | 72 |
| Oyelaran Consulting | 5,640 | 2026-08-02 | 2026-03-31 | 124 | 2025-09-30 | 306 | 63 |
| Abbott Consulting | 20,400 | 2026-08-14 | 2026-05-31 | 75 | 2026-01-31 | 195 | 75 |
| Yardley & Malhotra | 17,136 | 2026-08-15 | 2026-05-31 | 76 | 2025-09-30 | 319 | 76 |
| Lindqvist Legal | 16,320 | 2026-08-22 | 2026-03-31 | 144 | 2026-05-31 | 83 | 83 |

**Counts (query B):**
- The 10-point fall rule alone: **8 of 15 were flaggable 90+ days ahead, 7 only at 60 to 89 days, none under 60.** Shortest lead 72 days.
- Fall rule or under 50%, whichever first: 12 of 15 at 90+ days ($177,348 of the $209,064), 3 at 60 to 89. Median 144 days, max 319. Caution: for most of these the "under 50%" trigger is a level flag, not a trend, and 8 of the 15 trip it on 30 Sep 2025, the first month-end the data allows. Several were low and flat from May 2025 (Oyelaran sat at 3 of 10 seats for nine months). A level flag also catches the 41 red accounts that renewed anyway, so it is early but not selective.

**Already gone? (queries C, E, G).** No account had its licensed seats cut in the window (0 of 15 changed seats after Sep 2025), so seat count gives no signal. Active users at or before the first flag never fell below 3 (minimum 3 active users). But 3 small accounts, $16,920 ARR in all (Stonegate, Nair & Hume, Oyelaran), were already at 2 or fewer active users, or under 15% use, on or before the day the 10-point fall first showed. For those 3 the fall rule adds nothing; they had likely decided already. 7 of the 15 never got that low before their term end, and a further 5 got there only after the fall flag (as late as 1 to 53 days before renewal, or after it).

## 3. Honest read

Lead time is short but not zero. The earliest the fall rule can speak is 72 to 144 days before the term ends, about half the time under 90 days. A call has roughly 2 to 5 months to work with, so it is plausible for most, tight for 7 of 15, and likely too late for 3 small accounts. The data cannot say whether a call would have changed any outcome: nobody called in the replay, and every one of the 15 left, so we have no saved example. That is the case for a pilot, and why the save rate stays an assumption. Also, the decline is gradual (one or two active users lost a month, no cliff), which is what an account losing interest looks like, not one that decided on day one; but that is a reading of the pattern, not a test.

