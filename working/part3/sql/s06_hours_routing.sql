-- SAL-1 spec facts: share of inbound form leads arriving outside Jules's hours (8am to 5pm Central, Mon to Fri), first response by in/out of hours, owners.
-- ASSUMPTION: created_at is stored in Central time (no timezone column); check against first_response_at hour distribution.
CREATE TEMP TABLE l AS SELECT *, (dayofweek(created_at) BETWEEN 1 AND 5 AND hour(created_at) BETWEEN 8 AND 16) in_hours FROM sales.leads WHERE created_at >= DATE '2026-01-01' AND source_form IN ('demo_request','contact_sales');
.print '== in vs out of hours (inbound forms since Jan)'
SELECT in_hours, count(*) n, round(100.0*count(*)/sum(count(*)) OVER (),1) pct, round(median(date_diff('minute', created_at, first_response_at))/60.0,1) median_h_first_reply, count(*) FILTER (WHERE first_response_at IS NULL) never FROM l GROUP BY 1;
.print '== first response hour of day (sanity check on timezone)'
SELECT hour(first_response_at) h, count(*) FROM l WHERE first_response_at IS NOT NULL GROUP BY 1 ORDER BY 1;
.print '== owners'
SELECT owner, count(*) FROM l GROUP BY 1 ORDER BY 2 DESC;
.print '== real leads per month (inbound, converted or worked, not disqualified)'
SELECT date_trunc('month', created_at) m, count(*) FILTER (WHERE status='Converted to opportunity' OR (disqualified_reason IS NULL AND status IN ('Working','Nurture','Unresponsive'))) real_n, count(*) all_n FROM l GROUP BY 1 ORDER BY 1;
