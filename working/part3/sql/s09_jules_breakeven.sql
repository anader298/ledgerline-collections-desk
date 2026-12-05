-- Maya 09:42: smallest number of opportunities from the 199 (71 partner + 128 event) that makes 33 h of Jules's time worth it.
-- Cost of Jules's hour = base salary / 2080 h (ASSUMED: no benefits load; 40 h x 52 weeks). Value per opportunity = $3,624 expected first-year ARR (s08).
SELECT name, title, base_salary_usd,
  round(base_salary_usd/2080.0, 2) usd_per_hour,
  round(33*base_salary_usd/2080.0) cost_33h,
  round(1.3*33*base_salary_usd/2080.0) cost_33h_with_30pct_load,
  ceil(33*base_salary_usd/2080.0/3624) opps_to_break_even,
  ceil(1.3*33*base_salary_usd/2080.0/3624) opps_with_load
FROM people.employees WHERE name ILIKE 'Jules%';
-- What the 199 might yield: historical lead-to-opportunity rate for partner and event leads (all, answered or not; none of these sources have a first_response_at) since Jan, applied to 71 and 128.
SELECT source_form, count(*) answered, count(*) FILTER (WHERE opportunity_id IS NOT NULL) to_opp,
  round(100.0*count(*) FILTER (WHERE opportunity_id IS NOT NULL)/count(*),1) pct,
  round(CASE source_form WHEN 'partner_referral' THEN 71 ELSE 128 END * count(*) FILTER (WHERE opportunity_id IS NOT NULL)/count(*),1) expected_from_backlog
FROM sales.leads WHERE created_at >= DATE '2026-01-01' AND source_form IN ('partner_referral','event_scan') GROUP BY 1;
