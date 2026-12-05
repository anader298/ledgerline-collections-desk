-- The 14 disputed overdue invoices: what the customer said, ticket state, age, who holds it.
CREATE TEMP TABLE od AS SELECT * FROM finance.overdue_now;
SELECT od.invoice_id, od.customer_name, od.amount, od.is_top50, od.days_past_due,
       t.ticket_id, t.status AS ticket_status, t.category, t.assignee,
       t.created_at::date AS ticket_date, t.resolved_at::date AS resolved,
       left(t.subject, 70) AS subject
FROM od JOIN support.tickets t ON t.customer_id = od.customer_id
WHERE regexp_matches(t.subject || ' ' || t.body, od.invoice_id)
ORDER BY od.amount DESC;
