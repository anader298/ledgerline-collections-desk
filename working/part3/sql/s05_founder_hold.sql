-- Maya 09:07: cost of holding 'founder' leads for a one-minute Jules check; what were the 23 disqualified-with-no-reason leads?
CREATE TEMP TABLE l AS SELECT *, lower(split_part(email,'@',2)) dom FROM sales.leads WHERE created_at >= DATE '2026-09-01' AND source_form IN ('demo_request','contact_sales');
CREATE TEMP TABLE alll AS SELECT email, created_at FROM sales.leads;
CREATE TEMP TABLE cust_dom AS SELECT DISTINCT lower(split_part(email,'@',2)) dom FROM customers.contacts;
CREATE TEMP TABLE r AS SELECT l.*,
  (dom IN (SELECT dom FROM cust_dom)) OR EXISTS (SELECT 1 FROM alll a WHERE a.email=l.email AND a.created_at < l.created_at AND l.created_at - a.created_at < INTERVAL 30 DAY)
   OR dom IN ('gmail.com','yahoo.com','hotmail.com','outlook.com','icloud.com','proton.me','protonmail.com','aol.com') OR dom LIKE '%.edu' OR dom LIKE '%.ac.%' base_block,
  regexp_matches(lower(coalesce(job_title,'')), 'account executive|partnership|business development|sales|marketing|seo|agency|growth') sales_title,
  lower(coalesce(job_title,'')) LIKE '%founder%' founder,
  CASE WHEN status='Converted to opportunity' OR (disqualified_reason IS NULL AND status IN ('Working','Nurture','Unresponsive')) THEN 'real'
       ELSE coalesce(disqualified_reason,'disq, no reason') END outcome
FROM l;
CREATE TEMP TABLE p AS SELECT * FROM r WHERE NOT base_block AND NOT sales_title AND company_size_reported IN ('20-49','50-199','200-499','500+');
.print '== passing leads: founders held vs link'
SELECT outcome, count(*) passing, count(*) FILTER (WHERE founder) founder_held FROM p GROUP BY 1 ORDER BY 2 DESC;
.print '== weeks covered and held per week'
SELECT round(date_diff('day', min(created_at), max(created_at))/7.0,1) n_weeks, count(*) FILTER (WHERE founder) held, round(count(*) FILTER (WHERE founder) / (date_diff('day', min(created_at), max(created_at))/7.0),1) held_per_week FROM p;
.print '== the 23 no-reason rejections'
SELECT status, job_title, company_size_reported, left(message,110) m FROM p WHERE outcome='disq, no reason';
