-- R01 Renewal outcome by seat utilisation 3 months before term end.
-- Renewals = contract terms ending 2025-01-01..2026-10-31 with arr > 0.
-- Churned "at this renewal" = customer churned between term_end - 31 days and term_end + 62 days.
-- Run: duckdb -readonly dataroom.duckdb -f part2/sql/r01_renewal_backtest.sql
.mode markdown
WITH ends AS (
  SELECT k.customer_id, k.term_end, k.arr FROM customers.contracts k
  WHERE k.term_end BETWEEN DATE '2025-01-01' AND DATE '2026-10-31' AND k.arr > 0),
o AS (
  SELECT e.*, (c.status='churned' AND c.churn_date BETWEEN e.term_end - 31 AND e.term_end + 62) AS churned_here,
    (SELECT active_users*1.0/nullif(seats_licensed,0) FROM product.usage_monthly u
      WHERE u.customer_id=e.customer_id AND u.month = date_trunc('month', e.term_end) - INTERVAL 3 MONTH) AS util3
  FROM ends e JOIN customers.customers c USING (customer_id))
SELECT CASE WHEN util3 IS NULL THEN 'no usage data (before May 2025)' WHEN util3 < 0.5 THEN 'under 50%'
            WHEN util3 < 0.7 THEN '50 to 70%' ELSE '70% and up' END AS use_3m_before,
  count(*) renewals, count(*) FILTER (WHERE churned_here) churned,
  round(100.0*count(*) FILTER (WHERE churned_here)/count(*),1) churn_pct,
  coalesce(sum(arr) FILTER (WHERE churned_here),0) arr_lost
FROM o GROUP BY 1 ORDER BY 1;
