-- Maya 09:41: of the 742 never answered since Jan, how many look like real buyers by the same rules, how old are they, and what would booked meetings be worth?
CREATE TEMP TABLE l AS SELECT *, lower(split_part(email,'@',2)) dom FROM sales.leads WHERE created_at >= DATE '2026-01-01';
CREATE TEMP TABLE cust_dom AS SELECT DISTINCT lower(split_part(email,'@',2)) dom FROM customers.contacts;
CREATE TEMP TABLE n AS SELECT l.*,
  dom IN (SELECT dom FROM cust_dom) is_cust,
  EXISTS (SELECT 1 FROM l l2 WHERE l2.email=l.email AND l2.created_at < l.created_at AND l.created_at - l2.created_at < INTERVAL 30 DAY) is_repeat,
  regexp_matches(lower(coalesce(job_title,'')), 'account executive|partnership|business development|sales|marketing|seo|agency|growth') seller,
  company_size_reported IN ('20-49','50-199','200-499','500+') size_ok,
  date_diff('day', created_at, (SELECT max(created_at) FROM sales.leads)) age_days
FROM l WHERE first_response_at IS NULL;
.print '== never answered: total, pass rules, by form'
SELECT count(*) never, count(*) FILTER (WHERE NOT is_cust AND NOT is_repeat AND NOT seller AND size_ok) pass_rules,
  count(*) FILTER (WHERE NOT is_cust AND NOT is_repeat AND NOT seller AND size_ok AND source_form IN ('demo_request','contact_sales')) pass_rules_inbound_form
FROM n;
.print '== passing: age buckets (days before latest lead in data)'
SELECT CASE WHEN age_days<=30 THEN '0-30' WHEN age_days<=90 THEN '31-90' WHEN age_days<=180 THEN '91-180' ELSE '180+' END age, count(*) n
FROM n WHERE NOT is_cust AND NOT is_repeat AND NOT seller AND size_ok GROUP BY 1 ORDER BY min(age_days);
.print '== passing: by source_form, status'
SELECT source_form, status, count(*) FROM n WHERE NOT is_cust AND NOT is_repeat AND NOT seller AND size_ok GROUP BY ALL ORDER BY 3 DESC;
.print '== value of a meeting: inbound-sourced new-business opportunities since Jan 2025, closed'
SELECT source_channel, count(*) closed, count(*) FILTER (WHERE stage='Closed won') won, round(100.0*count(*) FILTER (WHERE stage='Closed won')/count(*),1) win_pct, round(avg(amount_arr) FILTER (WHERE stage='Closed won')) avg_won_arr
FROM sales.opportunities WHERE type ILIKE '%new%' AND stage IN ('Closed won','Closed lost') GROUP BY ROLLUP(1) ORDER BY 2 DESC;
.print '== opportunity types and stages'
SELECT type, stage, count(*) FROM sales.opportunities GROUP BY ALL ORDER BY 1,3 DESC;
.print '== workable never-answered (pass rules, not converted, not disqualified, not duplicate) by source, hours at 10 min each, and opportunities needed to equal one quarter of Jules at 18 h/week if each opp = $3,624 expected ARR (s08)'
SELECT source_form, count(*) n, count(*) FILTER (WHERE age_days<=90) under_90d, round(count(*)*10/60.0,1) hours_at_10min
FROM n WHERE NOT is_cust AND NOT is_repeat AND NOT seller AND size_ok AND status IN ('Unresponsive','Nurture','Working') GROUP BY ROLLUP(1) ORDER BY 2 DESC;
