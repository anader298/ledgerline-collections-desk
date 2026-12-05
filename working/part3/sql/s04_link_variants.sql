-- Variants of the rules-only link gate on the 630 leads with text (since 1 Sep). Builds on s03 logic.
CREATE TEMP TABLE l AS SELECT *, lower(split_part(email,'@',2)) dom FROM sales.leads WHERE created_at >= DATE '2026-09-01' AND source_form IN ('demo_request','contact_sales');
CREATE TEMP TABLE alll AS SELECT email, created_at FROM sales.leads;
CREATE TEMP TABLE cust_dom AS SELECT DISTINCT lower(split_part(email,'@',2)) dom FROM customers.contacts;
CREATE TEMP TABLE r AS SELECT l.*,
  (dom IN (SELECT dom FROM cust_dom)) OR EXISTS (SELECT 1 FROM alll a WHERE a.email=l.email AND a.created_at < l.created_at AND l.created_at - a.created_at < INTERVAL 30 DAY)
   OR dom IN ('gmail.com','yahoo.com','hotmail.com','outlook.com','icloud.com','proton.me','protonmail.com','aol.com') OR dom LIKE '%.edu' OR dom LIKE '%.ac.%' base_block,
  regexp_matches(lower(coalesce(job_title,'')), 'account executive|partnership|business development|sales|marketing|seo|agency|growth') sales_title,
  CASE WHEN status='Converted to opportunity' OR (disqualified_reason IS NULL AND status IN ('Working','Nurture','Unresponsive')) THEN 'real'
       ELSE coalesce(disqualified_reason,'disq, no reason') END outcome
FROM l;
.print '== size 10+ vs 20+, with and without seller-title rule: links by outcome'
SELECT outcome, count(*) n,
  count(*) FILTER (WHERE NOT base_block AND company_size_reported IN ('10-19','20-49','50-199','200-499','500+')) s10,
  count(*) FILTER (WHERE NOT base_block AND company_size_reported IN ('20-49','50-199','200-499','500+')) s20,
  count(*) FILTER (WHERE NOT base_block AND NOT sales_title AND company_size_reported IN ('20-49','50-199','200-499','500+')) s20_title
FROM r GROUP BY 1 ORDER BY 2 DESC;
.print '== real leads by reported size'
SELECT company_size_reported, count(*) FROM r WHERE outcome='real' GROUP BY 1 ORDER BY 1;
.print '== vendor titles'
SELECT job_title, count(*) FROM r WHERE outcome='Vendor pitch' GROUP BY 1 ORDER BY 2 DESC;
