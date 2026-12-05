-- Cost of an advance renewal note: share of subscription invoices (Jul-Sep 2026) later disputed, and minutes at 2 min per click (spot_check rate) plus an ASSUMED 20 min per change reply.
SELECT count(*) subs_jul_sep, 14 disputed, round(100.0*14/count(*),2) disputed_pct,
       40*2 click_min_month, round(40*14.0/count(*),2) replies_per_40, round(40*14.0/count(*)*20,1) reply_min_month,
       round((40*2 + 40*14.0/count(*)*20)/ (52/12.0),1) min_per_week
FROM finance.invoices WHERE type='subscription' AND issue_date BETWEEN DATE '2026-07-01' AND DATE '2026-09-30';
