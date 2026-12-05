-- Root cause of each disputed invoice (from the ticket text, coded by hand in d08) and the reissue workload.
CREATE TEMP TABLE cause(invoice_id VARCHAR, cause VARCHAR);
INSERT INTO cause VALUES
('INV-25730','promise not recorded'),('INV-25765','promise not recorded'),('INV-25811','promise not recorded'),
('INV-25711','promise not recorded'),('INV-25662','promise not recorded'),
('INV-25539','product change not billed'),('INV-25718','product change not billed'),('INV-25764','product change not billed'),
('INV-25822','product change not billed'),('INV-25787','product change not billed'),('INV-25712','product change not billed'),
('INV-25834','product change not billed'),
('INV-25750','customer details not used'),('INV-25757','customer details not used');
SELECT c.cause, count(*) n, round(sum(i.amount)) dollars FROM cause c JOIN finance.invoices i USING (invoice_id) GROUP BY 1 ORDER BY 3 DESC;
-- arrival rate: disputed invoices by issue month, and workload at an assumed 20 minutes per reissue
SELECT strftime(i.issue_date,'%Y-%m') mon, count(*) n FROM cause c JOIN finance.invoices i USING (invoice_id) GROUP BY 1 ORDER BY 1;
SELECT 14*20/60.0 backlog_hours, round(14/ (date_diff('week', DATE '2026-07-01', DATE '2026-10-31'))::DOUBLE, 2) per_week,
       round(14/ (date_diff('week', DATE '2026-07-01', DATE '2026-10-31'))::DOUBLE * 20, 1) min_per_week;
