-- Do the disputed customers' deal notes record the promise the invoice broke (waiver, discount, monthly, downgrade)?
CREATE TEMP TABLE named AS
SELECT DISTINCT i.invoice_id, i.customer_name, left(t.subject,50) subj
FROM finance.invoices i JOIN support.tickets t ON t.customer_id = i.customer_id
WHERE regexp_matches(t.subject || ' ' || t.body, i.invoice_id) AND i.status='overdue';
SELECT n.customer_name, n.subj, d.date, d.type, left(d.text, 160) note
FROM named n JOIN sales.deal_notes d ON lower(d.account_name) = lower(n.customer_name)
WHERE regexp_matches(lower(d.text), 'waiv|discount|monthly|downgrad|seat|fee|tax|cancel|merge|office|late')
ORDER BY n.customer_name, d.date;
SELECT count(DISTINCT n.customer_name) customers_with_any_note FROM named n JOIN sales.deal_notes d ON lower(d.account_name)=lower(n.customer_name);
