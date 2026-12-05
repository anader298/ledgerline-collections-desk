-- Sizing: can reminders alone hit the third-off target; disputed customers renewing soon; ticket age.
SELECT 211082 target, 120437 reminders_only, 211082-120437 gap, 154500 disputes_at_half, 309000 disputes_all,
       round(100.0*309000/633245,1) disputed_pct_of_overdue, round(100.0*199392/309000,1) top50_pct_of_disputed;
CREATE TEMP TABLE named AS
SELECT DISTINCT i.invoice_id, i.customer_id, i.amount, t.status tstatus, t.created_at::date tdate, t.resolved_at::date rdate
FROM finance.invoices i JOIN support.tickets t ON t.customer_id = i.customer_id
WHERE regexp_matches(t.subject || ' ' || t.body, i.invoice_id) AND i.status='overdue';
SELECT tstatus, count(*) n, round(sum(amount)) dollars,
       median(DATE '2026-10-31' - tdate) med_days_since_ticket, median(rdate - tdate) med_days_to_solve
FROM named GROUP BY 1;
SELECT count(DISTINCT n.customer_id) customers,
       count(DISTINCT n.customer_id) FILTER (WHERE cc.term_end <= DATE '2026-10-31' + 180) renew_within_180d,
       sum(DISTINCT cc.arr) FILTER (WHERE cc.term_end <= DATE '2026-10-31' + 180) arr_renewing_180d
FROM named n JOIN customers.current_contract cc USING (customer_id);
