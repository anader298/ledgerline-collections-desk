-- How many disqualified leads could rules alone catch (no AI)? Existing customer by email domain; repeat by email within 30 days.
CREATE TEMP TABLE l AS SELECT *, lower(split_part(email,'@',2)) dom FROM sales.leads WHERE created_at >= DATE '2026-01-01';
CREATE TEMP TABLE cust_dom AS SELECT DISTINCT lower(split_part(email,'@',2)) dom FROM customers.contacts;
SELECT disqualified_reason, count(*) n,
  count(*) FILTER (WHERE dom IN (SELECT dom FROM cust_dom)) domain_is_customer,
  count(*) FILTER (WHERE EXISTS (SELECT 1 FROM l l2 WHERE l2.email=l.email AND l2.created_at < l.created_at AND l.created_at - l2.created_at < INTERVAL 30 DAY)) repeat_30d,
  count(*) FILTER (WHERE dom IN ('gmail.com','yahoo.com','hotmail.com','outlook.com') OR dom LIKE '%.edu' OR dom LIKE '%.ac.%') freemail_or_edu
FROM l GROUP BY 1 ORDER BY 2 DESC;
-- time per lead today: 22 h/week over leads per week
SELECT round(count(*)/ (date_diff('day', min(created_at), max(created_at))/7.0),1) leads_per_week,
       round(22*60 / (count(*)/ (date_diff('day', min(created_at), max(created_at))/7.0)),1) min_per_lead_today
FROM l;
