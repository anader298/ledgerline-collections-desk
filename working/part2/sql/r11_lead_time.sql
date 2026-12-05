-- R11 Lead time (Maya Q3): did the 15 "usage fell 10+ points over 3 months" renewals show it early enough for a call to matter?
-- The 15 = replay red renewals (r10 rule 5 with known trend) that fell >= 10 pts over 3 months as of their scoring morning, all churned.
-- As-of rule, same as the replay: usage for month M (stored as the 1st of M) is known on the last day of month M+1
-- (replay: as_of 2025-10-31 uses September). A month-end D therefore sees usage up to month D-1 and the 3-month look back needs M-3.
-- Usage starts 2025-05, so the earliest possible month-end flag is 2025-09-30 (Aug usage vs May usage). Renewals before ~Dec 2025 are cut off by that.
-- "Flag" per month-end = usage fell >= 10 pts over 3 months OR utilisation under 50% (red). Both reported.
-- Run from the case folder:  duckdb -readonly dataroom.duckdb -f part2/sql/r11_lead_time.sql
.mode markdown
CREATE TEMP VIEW r AS SELECT * FROM read_parquet('tool/build/out/renewals_replay.parquet') WHERE band='red';
CREATE TEMP VIEW u AS SELECT customer_id, month m, seats_licensed seats, active_users au, active_users*1.0/nullif(seats_licensed,0) util
  FROM product.usage_monthly;
-- the 15
CREATE TEMP VIEW f15 AS
SELECT r.customer_id, r.customer_name, r.arr, r.churned, r.renewal_date::DATE renewal, r.as_of::DATE replay_flag_date, r.days_to_renewal replay_days
FROM r JOIN u ON u.customer_id=r.customer_id AND u.m = CAST(r.usage_month AS DATE) - INTERVAL 3 MONTH
WHERE u.util - r.util >= 0.10 - 1e-9;
-- every month-end D (known usage month = D's month minus 1) before the renewal date, with as-of fall and level
CREATE TEMP VIEW me AS
SELECT f.customer_id, f.customer_name, f.arr, f.renewal, f.replay_flag_date, f.replay_days,
  (date_trunc('month', d.d) + INTERVAL 1 MONTH - INTERVAL 1 DAY)::DATE AS month_end,
  d.m_known, cur.seats, cur.au, cur.util, p.util util3, p.util - cur.util fall_pts
FROM f15 f
CROSS JOIN LATERAL (SELECT unnest(generate_series(DATE '2025-09-01', DATE '2026-08-01', INTERVAL 1 MONTH))::DATE d, (unnest(generate_series(DATE '2025-09-01', DATE '2026-08-01', INTERVAL 1 MONTH)) - INTERVAL 1 MONTH)::DATE m_known) d
JOIN u cur ON cur.customer_id=f.customer_id AND cur.m=d.m_known
JOIN u p ON p.customer_id=f.customer_id AND p.m = d.m_known - INTERVAL 3 MONTH
WHERE (date_trunc('month', d.d) + INTERVAL 1 MONTH - INTERVAL 1 DAY)::DATE < f.renewal;

-- A. Per account: first month-end it crossed each trigger, and days before renewal (the churn/term-end date)
WITH t AS (
 SELECT customer_id, customer_name, arr, renewal, replay_flag_date, replay_days,
  min(month_end) FILTER (WHERE fall_pts >= 0.10 - 1e-9) first_fall10,
  min(month_end) FILTER (WHERE util < 0.5) first_under50,
  min(month_end) FILTER (WHERE fall_pts >= 0.10 - 1e-9 OR util < 0.5) first_any
 FROM me GROUP BY ALL)
SELECT customer_name, arr, renewal, first_fall10, renewal - first_fall10 days_ahead_fall10,
  first_under50, renewal - first_under50 days_ahead_under50,
  first_any, renewal - first_any days_ahead_any, replay_flag_date, replay_days days_at_replay_scoring
FROM t ORDER BY renewal;

-- B. How many were flaggable 90+ days ahead vs only inside 60 to 89 (earliest of either trigger; also the fall rule alone)
WITH t AS (
 SELECT customer_id, arr, renewal,
  min(month_end) FILTER (WHERE fall_pts >= 0.10 - 1e-9 OR util < 0.5) first_any,
  min(month_end) FILTER (WHERE fall_pts >= 0.10 - 1e-9) first_fall10
 FROM me GROUP BY ALL),
d AS (SELECT *, renewal-first_any dany, renewal-first_fall10 dfall FROM t)
SELECT count(*) accounts,
  count(*) FILTER (WHERE dany >= 90) any_90plus, count(*) FILTER (WHERE dany BETWEEN 60 AND 89) any_60_89, count(*) FILTER (WHERE dany < 60) any_under60,
  count(*) FILTER (WHERE dfall >= 90) fall10_90plus, count(*) FILTER (WHERE dfall BETWEEN 60 AND 89) fall10_60_89, count(*) FILTER (WHERE dfall < 60) fall10_under60,
  min(dany) min_days_any, median(dany) median_days_any, max(dany) max_days_any,
  sum(arr) FILTER (WHERE dany >= 90) arr_any_90plus, sum(arr) arr_total
FROM d;

-- C. "Already gone" check: seats and active users at each month-end up to and including the first flag month.
--    already_gone = at or before the first flag, active users <= 1 or utilisation under 10%
WITH t AS (SELECT customer_id, min(month_end) FILTER (WHERE fall_pts >= 0.10 - 1e-9 OR util < 0.5) first_any FROM me GROUP BY 1)
SELECT me.customer_name, t.first_any, min(me.util) FILTER (WHERE me.month_end <= t.first_any) min_util_to_flag,
  min(me.au) FILTER (WHERE me.month_end <= t.first_any) min_active_users_to_flag,
  min(me.seats) FILTER (WHERE me.month_end <= t.first_any) min_seats_to_flag,
  max(me.seats) FILTER (WHERE me.month_end <= t.first_any) max_seats_to_flag,
  bool_or(me.au <= 1 OR me.util < 0.10) FILTER (WHERE me.month_end <= t.first_any) already_gone
FROM me JOIN t USING (customer_id) GROUP BY me.customer_name, t.first_any ORDER BY t.first_any;

-- D. Usage path of each of the 15 (all months with data), so the decline can be read directly: util by month, oldest first
SELECT f.customer_name, f.renewal,
  string_agg(strftime(u.m,'%y-%m') || ':' || printf('%d/%d', u.au, u.seats), '  ' ORDER BY u.m) active_over_seats_by_month
FROM f15 f JOIN u ON u.customer_id=f.customer_id AND u.m < f.renewal GROUP BY f.customer_name, f.renewal ORDER BY f.renewal;

-- E. Near zero? First month-end each account was at or under 2 active users, or under 15% utilisation (as-of: month M known at end of M+1),
--    against the date the 10-point fall first showed. near_zero_before_fall_flag = true would mean "already gone when we spotted it".
WITH ff AS (SELECT customer_id, min(month_end) FILTER (WHERE fall_pts >= 0.10 - 1e-9) first_fall10 FROM me GROUP BY 1),
nz AS (SELECT f.customer_id, f.customer_name, f.renewal, min((date_trunc('month', u.m) + INTERVAL 2 MONTH - INTERVAL 1 DAY)::DATE) first_near_zero
       FROM f15 f JOIN u ON u.customer_id=f.customer_id WHERE u.au <= 2 OR u.util < 0.15 GROUP BY ALL)
SELECT f.customer_name, ff.first_fall10, nz.first_near_zero, nz.renewal - nz.first_near_zero days_before_renewal_at_near_zero,
  nz.first_near_zero <= ff.first_fall10 AS near_zero_before_fall_flag
FROM f15 f JOIN ff USING (customer_id) LEFT JOIN nz USING (customer_id) ORDER BY f.renewal;

-- F. Seat count: did licensed seats change in the flag window (Sep 2025 on) for any of the 15?
SELECT 'accounts whose licensed seats changed after Sep 2025' k, count(*) n FROM (SELECT customer_id FROM me GROUP BY 1 HAVING count(DISTINCT seats) > 1);

-- G. Summary of E: accounts already at near zero on or before the day the 10-point fall first showed
WITH ff AS (SELECT customer_id, min(month_end) FILTER (WHERE fall_pts >= 0.10 - 1e-9) first_fall10 FROM me GROUP BY 1),
nz AS (SELECT f.customer_id, min((date_trunc('month', u.m) + INTERVAL 2 MONTH - INTERVAL 1 DAY)::DATE) first_near_zero
       FROM f15 f JOIN u ON u.customer_id=f.customer_id WHERE u.au <= 2 OR u.util < 0.15 GROUP BY 1)
SELECT count(*) accounts, count(*) FILTER (WHERE nz.first_near_zero <= ff.first_fall10) already_near_zero_at_flag,
  sum(f.arr) FILTER (WHERE nz.first_near_zero <= ff.first_fall10) arr_already_near_zero, sum(f.arr) arr_all_15,
  count(*) FILTER (WHERE nz.first_near_zero IS NULL) never_near_zero
FROM f15 f JOIN ff USING (customer_id) LEFT JOIN nz USING (customer_id);
