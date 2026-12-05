-- Maya 09:04: in the replay on the 630 leads with text (since 1 Sep), how many students, vendors or existing customers would get a booking link, and what share of real leads gets one untouched?
-- Rules-only gate (AI reader in shadow, decides nothing). A lead gets the link only if ALL hold:
--   inbound form (demo_request or contact_sales); email domain not a customer's; no same email in prior 30 days;
--   not freemail / .edu / .ac.; company size reported and 10 or more.
CREATE TEMP TABLE l AS SELECT *, lower(split_part(email,'@',2)) dom FROM sales.leads WHERE created_at >= DATE '2026-09-01';
CREATE TEMP TABLE alll AS SELECT email, created_at FROM sales.leads;
CREATE TEMP TABLE cust_dom AS SELECT DISTINCT lower(split_part(email,'@',2)) dom FROM customers.contacts;
CREATE TEMP TABLE g AS SELECT l.*,
  source_form IN ('demo_request','contact_sales') inbound,
  dom IN (SELECT dom FROM cust_dom) is_cust_dom,
  EXISTS (SELECT 1 FROM alll a WHERE a.email=l.email AND a.created_at < l.created_at AND l.created_at - a.created_at < INTERVAL 30 DAY) is_repeat,
  (dom IN ('gmail.com','yahoo.com','hotmail.com','outlook.com','icloud.com','proton.me','protonmail.com','aol.com') OR dom LIKE '%.edu' OR dom LIKE '%.ac.%') is_free_edu,
  company_size_reported IN ('10-19','20-49','50-199','200-499','500+') size_ok,
  CASE WHEN status='Converted to opportunity' THEN 'real: converted'
       WHEN disqualified_reason IS NULL AND status IN ('Working','Nurture','Unresponsive') THEN 'real: worked, not disqualified'
       ELSE coalesce(disqualified_reason, 'disqualified, no reason') END outcome
FROM l;
CREATE TEMP TABLE r AS SELECT *, (inbound AND NOT is_cust_dom AND NOT is_repeat AND NOT is_free_edu AND size_ok) gets_link FROM g;
.print '== by outcome, inbound only: leads, would get link'
SELECT outcome, count(*) inbound_leads, count(*) FILTER (WHERE gets_link) link FROM r WHERE inbound GROUP BY 1 ORDER BY 2 DESC;
.print '== real leads (inbound): share getting link untouched'
SELECT count(*) real_inbound, count(*) FILTER (WHERE gets_link) link, round(100.0*count(*) FILTER (WHERE gets_link)/count(*),1) pct FROM r WHERE inbound AND outcome LIKE 'real%';
.print '== converted only'
SELECT count(*) n, count(*) FILTER (WHERE gets_link) link FROM r WHERE inbound AND outcome='real: converted';
.print '== why real leads miss the link'
SELECT count(*) FILTER (WHERE is_cust_dom) cust_dom, count(*) FILTER (WHERE is_repeat) rep, count(*) FILTER (WHERE is_free_edu) free_edu, count(*) FILTER (WHERE NOT size_ok OR company_size_reported IS NULL) size_missing_or_small FROM r WHERE inbound AND outcome LIKE 'real%' AND NOT gets_link;
.print '== bad links: students, vendors, existing, competitor, spam'
SELECT count(*) FILTER (WHERE gets_link AND outcome IN ('Student or researcher','Vendor pitch','Existing customer','Suspected competitor','Spam or test')) bad_links, count(*) FILTER (WHERE gets_link) all_links FROM r WHERE inbound;
