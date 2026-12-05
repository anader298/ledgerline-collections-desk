-- R10 Cutting false alarms (Q2 for Maya). Replay red renewals only, every feature known as of the
-- morning the renewal was first scored (no look-ahead). Same 69 red renewals as r08.
-- Run from the case folder:
--   duckdb -readonly dataroom.duckdb -f part2/sql/r10_false_alarms.sql
-- Not testable on this replay, and why:
--   open tickets : ticket rows only start 2026-07-01, after the last replay morning (2026-05-31)
--   admin logins : the usage table has totals per account, no per-user or admin rows
.mode markdown
CREATE TEMP VIEW r AS SELECT * FROM read_parquet('tool/build/out/renewals_replay.parquet') WHERE band='red';

-- as-of features. usage_month is the last complete month before as_of; the 3-month look back is
-- usage_month - 3 months and only exists from September 2025 on (usage starts May 2025).
CREATE TEMP VIEW f AS
SELECT r.customer_id, r.customer_name, r.account_manager, r.as_of::DATE AS as_of, r.arr, r.churned,
  r.util, u3.util3,
  r.seats_licensed, u3.seats3, r.logins, u3.logins3, r.nps_detractor,
  (r.uses_retainers IS NOT TRUE AND r.uses_milestones IS NOT TRUE AND r.uses_client_portal IS NOT TRUE) AS no_modules,
  coalesce(o.overdue_n,0) overdue_n, coalesce(o.overdue_30,0) overdue_30,
  -- rule flags (NULL trend means we cannot tell; the rules below keep those accounts flagged)
  (r.util < 0.30) AS f_under30,
  (u3.util3 IS NULL) AS trend_unknown,
  (r.util < u3.util3) AS f_falling3,
  (u3.util3 - r.util >= 0.10 - 1e-9) AS f_falling3_10pt,
  (r.seats_licensed < u3.seats3) AS f_seat_cut,
  (r.logins < u3.logins3 * 0.8) AS f_logins_down20,
  (coalesce(o.overdue_n,0) > 0) AS f_overdue,
  (coalesce(o.overdue_30,0) > 0) AS f_overdue30
FROM r
LEFT JOIN (SELECT customer_id, CAST(month AS DATE) m, active_users*1.0/nullif(seats_licensed,0) util3,
                  seats_licensed seats3, logins logins3 FROM product.usage_monthly) u3
  ON u3.customer_id = r.customer_id AND u3.m = CAST(r.usage_month AS DATE) - INTERVAL 3 MONTH
LEFT JOIN (SELECT r2.customer_id, r2.as_of,
             count(*) overdue_n, count(*) FILTER (WHERE r2.as_of::DATE - i.due_date >= 30) overdue_30
           FROM r r2 JOIN finance.invoices i ON i.customer_id = r2.customer_id
           WHERE i.issue_date <= r2.as_of::DATE AND i.due_date < r2.as_of::DATE
             AND (i.paid_date IS NULL OR i.paid_date > r2.as_of::DATE)
           GROUP BY 1,2) o ON o.customer_id = r.customer_id AND o.as_of = r.as_of;

-- A. Coverage: how many of the 69 red renewals have each fact (so no result is read as stronger than it is)
SELECT count(*) red, count(*) FILTER (WHERE NOT trend_unknown) with_3m_trend,
  count(*) FILTER (WHERE seats3 IS NOT NULL) with_seat_history,
  count(*) FILTER (WHERE f_overdue) with_overdue_invoice, count(*) FILTER (WHERE f_overdue30) with_30d_overdue,
  count(*) FILTER (WHERE nps_detractor) nps_detractor, count(*) FILTER (WHERE no_modules) no_modules_used
FROM f;

-- B. Single and combined tightening rules. A red renewal stays on the Monday email only if the rule is true.
CREATE TEMP VIEW rules AS
SELECT * FROM (VALUES
 ( 0,'Baseline: every red (under 50% of seats active)'),
 ( 1,'Under 30% of seats active'),
 ( 2,'Under 35% of seats active'),
 ( 3,'Usage fell over 3 months (unknown trend stays flagged)'),
 ( 4,'Usage fell over 3 months (unknown trend dropped)'),
 ( 5,'Usage fell 10+ points over 3 months (unknown stays flagged)'),
 ( 6,'Seat count cut vs 3 months ago (unknown history dropped)'),
 ( 7,'Logins down 20%+ vs 3 months ago (unknown dropped)'),
 ( 8,'Any overdue invoice as of that morning'),
 ( 9,'Invoice 30+ days overdue as of that morning'),
 (10,'NPS detractor (6 or under) in prior year'),
 (11,'No retainers, milestones or portal in use'),
 (12,'Under 30% OR fell over 3 months (unknown stays)'),
 (13,'Under 30% AND fell over 3 months (unknown stays)'),
 (14,'Under 35% OR usage fell 10+ points (unknown stays)')
) t(id, rule);
CREATE TEMP VIEW hit AS
SELECT rules.id, rules.rule, f.* FROM rules LEFT JOIN f ON
  CASE rules.id
    WHEN 0 THEN true
    WHEN 1 THEN f.util < 0.30
    WHEN 2 THEN f.util < 0.35
    WHEN 3 THEN f.trend_unknown OR f.f_falling3
    WHEN 4 THEN coalesce(f.f_falling3,false)
    WHEN 5 THEN f.trend_unknown OR f.f_falling3_10pt
    WHEN 6 THEN coalesce(f.f_seat_cut,false)
    WHEN 7 THEN coalesce(f.f_logins_down20,false)
    WHEN 8 THEN f.f_overdue
    WHEN 9 THEN f.f_overdue30
    WHEN 10 THEN f.nps_detractor
    WHEN 11 THEN f.no_modules
    WHEN 12 THEN f.f_under30 OR f.trend_unknown OR f.f_falling3
    WHEN 13 THEN f.f_under30 AND (f.trend_unknown OR f.f_falling3)
    WHEN 14 THEN f.util < 0.35 OR f.trend_unknown OR f.f_falling3_10pt
  END;
SELECT id, rule, count(customer_id) red_count,
  count(*) FILTER (WHERE churned) churned_caught_of_35,
  count(*) FILTER (WHERE NOT churned) false_alarms,
  round(100.0*count(*) FILTER (WHERE churned)/nullif(count(customer_id),0),1) precision_pct,
  coalesce(sum(arr) FILTER (WHERE churned),0) churned_arr_caught,
  round(100.0*coalesce(sum(arr) FILTER (WHERE churned),0)/446712,1) pct_of_all_churned_arr
FROM hit GROUP BY id, rule ORDER BY id;

-- C. The same rules measured only on renewals where the 3-month trend is known (Sep 2025 on),
--    so the trend rules are not judged on accounts that have no history.
SELECT id, rule, count(customer_id) red_count, count(*) FILTER (WHERE churned) churned_caught_of_18,
  count(*) FILTER (WHERE NOT churned) false_alarms,
  round(100.0*count(*) FILTER (WHERE churned)/nullif(count(customer_id),0),1) precision_pct,
  coalesce(sum(arr) FILTER (WHERE churned),0) churned_arr_caught,
  round(100.0*coalesce(sum(arr) FILTER (WHERE churned),0)/(SELECT sum(arr) FROM f WHERE churned AND NOT trend_unknown),1) pct_of_these_churned_arr,
  coalesce(sum(arr) FILTER (WHERE NOT churned),0) renewed_arr_flagged
FROM hit WHERE customer_id IS NULL OR NOT trend_unknown GROUP BY id, rule ORDER BY id;

-- D. Ranking: send every red, but order each month's list by a score. Top N per monthly list.
--    A = lowest seat use first.  B = biggest ARR first (today's desk order).
--    C = points: under 30% (+2), usage fell over 3 months (+2), seat cut (+1), overdue invoice (+1), then lowest use.
--    D = biggest 3-month fall in seat use first (accounts with no history last).
--    Two scopes: all 69 reds, and the 43 reds where the 3-month history exists (Sep 2025 on).
CREATE TEMP VIEW scored AS
SELECT f.*, (CASE WHEN util < 0.30 THEN 2 ELSE 0 END + CASE WHEN f_falling3 THEN 2 ELSE 0 END
   + CASE WHEN f_seat_cut THEN 1 ELSE 0 END + CASE WHEN f_overdue THEN 1 ELSE 0 END) AS points,
  coalesce(util3 - util, -1) AS fall FROM f;
CREATE TEMP VIEW ranked AS
SELECT s.*, 'all 69 reds' AS scope,
  row_number() OVER (PARTITION BY as_of ORDER BY util, customer_id) rk_util,
  row_number() OVER (PARTITION BY as_of ORDER BY arr DESC, customer_id) rk_arr,
  row_number() OVER (PARTITION BY as_of ORDER BY points DESC, util, customer_id) rk_pts,
  row_number() OVER (PARTITION BY as_of ORDER BY fall DESC, util, customer_id) rk_fall
FROM scored s
UNION ALL
SELECT s.*, '43 reds with 3-month history',
  row_number() OVER (PARTITION BY as_of ORDER BY util, customer_id),
  row_number() OVER (PARTITION BY as_of ORDER BY arr DESC, customer_id),
  row_number() OVER (PARTITION BY as_of ORDER BY points DESC, util, customer_id),
  row_number() OVER (PARTITION BY as_of ORDER BY fall DESC, util, customer_id)
FROM scored s WHERE NOT trend_unknown;
WITH n AS (SELECT unnest([1,2,3,5]) AS top_n),
x AS (
  SELECT scope, 'A lowest seat use first' ord, n.top_n, rk_util rk, ranked.churned, ranked.arr FROM ranked, n
  UNION ALL SELECT scope, 'B biggest ARR first (today)', n.top_n, rk_arr, churned, arr FROM ranked, n
  UNION ALL SELECT scope, 'C points score', n.top_n, rk_pts, churned, arr FROM ranked, n
  UNION ALL SELECT scope, 'D biggest 3-month fall first', n.top_n, rk_fall, churned, arr FROM ranked, n)
SELECT scope, ord order_by, top_n per_month_list, count(*) FILTER (WHERE rk <= top_n) accounts_picked,
  count(*) FILTER (WHERE rk <= top_n AND churned) churners_in_top,
  round(100.0*count(*) FILTER (WHERE rk <= top_n AND churned)/count(*) FILTER (WHERE rk <= top_n),1) hit_rate_pct,
  round(100.0*count(*) FILTER (WHERE rk <= top_n AND churned)/count(*) FILTER (WHERE churned),1) pct_of_red_churners,
  coalesce(sum(arr) FILTER (WHERE rk <= top_n AND churned),0) churned_arr_in_top
FROM x GROUP BY scope, ord, top_n ORDER BY scope DESC, ord, top_n;

-- E. Monthly list size (what an account manager actually faces) and the points score vs outcome
SELECT as_of, count(*) reds, count(*) FILTER (WHERE churned) churned, count(DISTINCT account_manager) managers FROM f GROUP BY 1 ORDER BY 1;
SELECT points, count(*) reds, count(*) FILTER (WHERE churned) churned, count(*) FILTER (WHERE NOT churned) renewed,
  round(100.0*count(*) FILTER (WHERE churned)/count(*),1) churn_pct FROM scored GROUP BY 1 ORDER BY 1 DESC;

-- F. Is the 10-point rule robust? Threshold sensitivity and an early/late split (reds with 3-month history only).
--    Thresholds were looked at on this same data, so read the split as a sanity check, not a proof.
WITH k AS (SELECT *, (util3 - util) AS fall_pts FROM f WHERE NOT trend_unknown),
t AS (SELECT unnest([0.00,0.05,0.10,0.15,0.20]) AS pts)
SELECT pts AS fell_at_least, count(*) FILTER (WHERE fall_pts >= pts - 1e-9) flagged,
  count(*) FILTER (WHERE fall_pts >= pts - 1e-9 AND churned) churned_caught_of_18,
  count(*) FILTER (WHERE fall_pts >= pts - 1e-9 AND NOT churned) false_alarms,
  coalesce(sum(arr) FILTER (WHERE fall_pts >= pts - 1e-9 AND churned),0) churned_arr_caught
FROM k, t GROUP BY pts ORDER BY pts;
WITH k AS (SELECT *, (util3 - util) AS fall_pts, CASE WHEN as_of < DATE '2026-01-01' THEN '1 Sep to Dec 2025' ELSE '2 Jan to May 2026' END half
           FROM f WHERE NOT trend_unknown)
SELECT half, count(*) reds, count(*) FILTER (WHERE churned) churned,
  count(*) FILTER (WHERE fall_pts >= 0.10 - 1e-9) flagged_by_rule,
  count(*) FILTER (WHERE fall_pts >= 0.10 - 1e-9 AND churned) caught,
  count(*) FILTER (WHERE fall_pts >= 0.10 - 1e-9 AND NOT churned) false_alarms
FROM k GROUP BY half ORDER BY half;

-- G. Churned reds each rule would have hidden: those NOT in the 10-point rule (known trend), and under-30% misses
SELECT 'missed by 10-point rule' rule, customer_name, as_of, arr, round(util,3) util, round(util3,3) util_3m_before
FROM f WHERE churned AND NOT trend_unknown AND NOT (util3 - util >= 0.10 - 1e-9)
UNION ALL
SELECT 'unknown trend (replay start, would be known live)', customer_name, as_of, arr, round(util,3), NULL
FROM f WHERE churned AND trend_unknown ORDER BY 1, arr DESC;
