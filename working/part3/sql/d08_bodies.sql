SELECT DISTINCT i.invoice_id, left(t.body, 330) body
FROM finance.invoices i JOIN support.tickets t ON t.customer_id = i.customer_id
WHERE regexp_matches(t.subject || ' ' || t.body, i.invoice_id) AND i.status='overdue' ORDER BY 1;
