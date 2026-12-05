-- R02 Active accounts under 50% seat use in the latest usage month (Oct 2026), by plan, and those renewing in the next 90 days.
.mode markdown
WITH u AS (SELECT customer_id, active_users*1.0/nullif(seats_licensed,0) util FROM product.usage_monthly
           WHERE month = (SELECT max(month) FROM product.usage_monthly))
SELECT coalesce(c.plan,'ALL') plan, count(*) accounts, sum(c.current_arr) arr,
  count(*) FILTER (WHERE c.renewal_date BETWEEN DATE '2026-11-01' AND DATE '2027-01-31') renew_next_90d,
  coalesce(sum(c.current_arr) FILTER (WHERE c.renewal_date BETWEEN DATE '2026-11-01' AND DATE '2027-01-31'),0) arr_next_90d
FROM customers.customers c JOIN u USING (customer_id)
WHERE c.status='active' AND u.util < 0.5
GROUP BY ROLLUP (c.plan) ORDER BY arr;
