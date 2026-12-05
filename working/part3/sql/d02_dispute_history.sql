-- Every invoice ever named in a ticket: how it ended and how late it was paid, vs invoices never disputed.
CREATE TEMP TABLE named AS
SELECT DISTINCT i.invoice_id, t.category, t.status AS tstatus
FROM finance.invoices i JOIN support.tickets t ON t.customer_id = i.customer_id
WHERE regexp_matches(t.subject || ' ' || t.body, i.invoice_id);
SELECT CASE WHEN n.invoice_id IS NULL THEN 'never in a ticket' ELSE 'named in a ticket' END grp,
       i.status, count(*) n, round(sum(i.amount)) dollars,
       median(i.paid_date - i.due_date) med_days_late_when_paid
FROM finance.invoices i LEFT JOIN (SELECT DISTINCT invoice_id FROM named) n USING (invoice_id)
GROUP BY ALL ORDER BY 1,2;
SELECT strftime(i.issue_date,'%Y-%m') mon, count(*) n_named, round(sum(i.amount)) dollars
FROM finance.invoices i WHERE invoice_id IN (SELECT invoice_id FROM named) GROUP BY 1 ORDER BY 1;
SELECT category, count(*) n FROM named GROUP BY 1 ORDER BY 2 DESC;
