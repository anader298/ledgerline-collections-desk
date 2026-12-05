-- Written-off invoices: did the customer raise a Billing ticket between issue and write-off horizon?
SELECT CASE WHEN EXISTS (SELECT 1 FROM support.tickets t WHERE t.customer_id=i.customer_id AND t.category='Billing'
         AND t.created_at::date BETWEEN i.issue_date - 15 AND i.due_date + 60) THEN 'billing ticket near invoice' ELSE 'no billing ticket' END grp,
       count(*) n, round(sum(amount)) dollars
FROM finance.invoices i WHERE status='written_off' GROUP BY 1;
-- Same split for paid invoices, for a base rate
SELECT CASE WHEN EXISTS (SELECT 1 FROM support.tickets t WHERE t.customer_id=i.customer_id AND t.category='Billing'
         AND t.created_at::date BETWEEN i.issue_date - 15 AND i.due_date + 60) THEN 'billing ticket near invoice' ELSE 'no billing ticket' END grp,
       count(*) n, round(100.0*count(*) / sum(count(*)) over (),1) pct
FROM finance.invoices i WHERE status IN ('paid','written_off') GROUP BY 1;
-- write-off rate by group
SELECT CASE WHEN EXISTS (SELECT 1 FROM support.tickets t WHERE t.customer_id=i.customer_id AND t.category='Billing'
         AND t.created_at::date BETWEEN i.issue_date - 15 AND i.due_date + 60) THEN 'billing ticket near invoice' ELSE 'no billing ticket' END grp,
       round(100.0*avg((status='written_off')::int),2) writeoff_rate_pct, count(*) n
FROM finance.invoices i WHERE status IN ('paid','written_off') GROUP BY 1;
-- Billing tickets per quarter
SELECT strftime(created_at,'%Y-Q') || quarter(created_at) q, count(*) FILTER (WHERE category='Billing') billing, count(*) all_t
FROM support.tickets GROUP BY 1 ORDER BY 1;
