-- Did the 7 product-change customers tell Support about the change BEFORE the disputed invoice was issued?
CREATE TEMP TABLE pc(invoice_id VARCHAR);
INSERT INTO pc VALUES ('INV-25539'),('INV-25718'),('INV-25764'),('INV-25822'),('INV-25787'),('INV-25712'),('INV-25834');
SELECT i.invoice_id, i.issue_date, t.created_at::date tdate, t.category, left(t.subject,60) subj
FROM pc JOIN finance.invoices i USING (invoice_id)
JOIN support.tickets t ON t.customer_id = i.customer_id AND t.created_at::date < i.issue_date AND t.created_at::date >= i.issue_date - 120
ORDER BY 1, 3;
