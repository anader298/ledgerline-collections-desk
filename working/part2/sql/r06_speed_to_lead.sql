-- R06 Lead to opportunity rate by first response time (spam excluded).
.mode markdown
SELECT CASE WHEN first_response_at IS NULL THEN 'never answered'
            WHEN date_diff('hour',created_at,first_response_at) < 1 THEN 'under 1h'
            WHEN date_diff('hour',created_at,first_response_at) < 4 THEN '1 to 4h'
            WHEN date_diff('hour',created_at,first_response_at) < 24 THEN '4 to 24h' ELSE '24h+' END response,
       count(*) leads, round(100.0*count(opportunity_id)/count(*),1) to_opportunity_pct
FROM sales.leads WHERE disqualified_reason IS NULL OR disqualified_reason NOT ILIKE '%spam%'
GROUP BY 1 ORDER BY 1;
