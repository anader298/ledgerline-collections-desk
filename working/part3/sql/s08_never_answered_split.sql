-- Correction check: the 742 never-answered since Jan, by source form. Which are inbound hand-raisers?
CREATE TEMP TABLE l AS SELECT * FROM sales.leads WHERE created_at >= DATE '2026-01-01' AND first_response_at IS NULL;
SELECT source_form, count(*) n, count(*) FILTER (WHERE disqualified_reason IS NULL AND status IN ('Working','Nurture','Unresponsive','Converted to opportunity')) not_disq FROM l GROUP BY ROLLUP(1) ORDER BY 2 DESC;
.print '== inbound forms never answered: disposition'
SELECT status, coalesce(disqualified_reason,'-') reason, count(*) FROM l WHERE source_form IN ('demo_request','contact_sales') GROUP BY ALL ORDER BY 3 DESC;
.print '== expected new ARR per new-business opportunity, by channel (closed since data start)'
SELECT source_channel, count(*) closed, round(avg(CASE WHEN stage='Closed won' THEN amount_arr ELSE 0 END)) exp_arr_per_opp
FROM sales.opportunities WHERE type='New business' AND stage IN ('Closed won','Closed lost') AND source_channel IN ('event','partner','outbound') GROUP BY ROLLUP(1) ORDER BY 1;
