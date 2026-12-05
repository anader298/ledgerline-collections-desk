-- Pre-send check: does each invoice equal the contract in force on its issue date (arr * months/12)?
CREATE TEMP TABLE named AS
SELECT DISTINCT i.invoice_id FROM finance.invoices i JOIN support.tickets t ON t.customer_id = i.customer_id
WHERE regexp_matches(t.subject || ' ' || t.body, i.invoice_id);
CREATE TEMP TABLE chk AS
SELECT i.invoice_id, i.customer_name, i.type, i.issue_date, i.amount, i.service_period_months m,
       c.arr, round(c.arr * i.service_period_months / 12.0, 2) expected,
       round(i.amount - c.arr * i.service_period_months / 12.0, 2) diff,
       i.invoice_id IN (SELECT * FROM named) disputed, i.status
FROM finance.invoices i
LEFT JOIN customers.contracts c ON c.customer_id = i.customer_id AND i.issue_date BETWEEN c.term_start AND c.term_end;
SELECT invoice_id, customer_name, type, amount, expected, diff FROM chk WHERE disputed ORDER BY amount DESC;
SELECT type, disputed, count(*) n,
       count(*) FILTER (WHERE abs(diff) > 1) mismatch, count(*) FILTER (WHERE expected IS NULL) no_contract
FROM chk WHERE issue_date >= DATE '2026-01-01' GROUP BY ALL ORDER BY 1,2;
