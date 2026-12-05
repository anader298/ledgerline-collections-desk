-- Can product.usage_monthly see the 7 product-change disputes before the invoice? Month before issue vs issue month.
CREATE TEMP TABLE pc(invoice_id VARCHAR, what VARCHAR);
INSERT INTO pc VALUES ('INV-25539','portal cancelled'),('INV-25718','time tracking cancelled'),('INV-25764','downgrade'),
 ('INV-25822','annual to monthly'),('INV-25787','merge double count'),('INV-25712','seats 24 vs 17'),('INV-25834','3 left seats');
SELECT p.what, i.issue_date, u.month, u.seats_licensed, u.active_users, u.uses_client_portal portal, u.uses_retainers ret, u.uses_milestones mil
FROM pc p JOIN finance.invoices i USING (invoice_id)
JOIN product.usage_monthly u ON u.customer_id = i.customer_id AND u.month BETWEEN date_trunc('month', i.issue_date) - INTERVAL 2 MONTH AND date_trunc('month', i.issue_date)
ORDER BY p.what, u.month;
