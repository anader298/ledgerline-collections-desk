-- SAL-1 sizing: volume, response time, junk reaching sales, existing customers, conversion.
SELECT strftime(created_at,'%Y-%m') mon, count(*) n FROM sales.leads WHERE created_at >= DATE '2026-05-01' GROUP BY 1 ORDER BY 1;
SELECT round(median(epoch(first_response_at - created_at))/3600.0,1) median_hours_to_first_response,
       round(quantile_cont(epoch(first_response_at - created_at)/3600.0, 0.9),1) p90_hours,
       count(*) FILTER (WHERE first_response_at IS NULL) no_response, count(*) n
FROM sales.leads WHERE created_at >= DATE '2026-01-01';
SELECT coalesce(disqualified_reason,'(not disqualified)') reason, count(*) n FROM sales.leads WHERE created_at >= DATE '2026-01-01' GROUP BY 1 ORDER BY 2 DESC;
SELECT status, count(*) n, count(opportunity_id) with_opp FROM sales.leads WHERE created_at >= DATE '2026-01-01' GROUP BY 1 ORDER BY 2 DESC;
