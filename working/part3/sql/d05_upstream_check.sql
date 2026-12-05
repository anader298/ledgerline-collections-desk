-- Upstream checks on the contract behind each invoice: seats vs active users that month, price vs 2025 list.
CREATE TEMP TABLE named AS
SELECT DISTINCT i.invoice_id FROM finance.invoices i JOIN support.tickets t ON t.customer_id = i.customer_id
WHERE regexp_matches(t.subject || ' ' || t.body, i.invoice_id);
CREATE TEMP TABLE chk AS
SELECT i.invoice_id, i.customer_name, i.issue_date, c.plan, c.seats, c.price_per_seat_per_month p, c.change_type,
       u.seats_licensed, u.active_users,
       CASE c.plan WHEN 'Core' THEN 47 WHEN 'Growth' THEN 68 WHEN 'Enterprise' THEN 88 END list_p,
       i.invoice_id IN (SELECT * FROM named) disputed
FROM finance.invoices i
JOIN customers.contracts c ON c.customer_id = i.customer_id AND i.issue_date BETWEEN c.term_start AND c.term_end
LEFT JOIN product.usage_monthly u ON u.customer_id = i.customer_id AND u.month = date_trunc('month', i.issue_date)
WHERE i.type = 'subscription' AND i.issue_date >= DATE '2026-01-01';
SELECT invoice_id, customer_name, plan, seats, seats_licensed, active_users, p, list_p, change_type FROM chk WHERE disputed;
SELECT disputed, count(*) n,
  count(*) FILTER (WHERE active_users > seats) users_over_seats,
  count(*) FILTER (WHERE seats_licensed <> seats) usage_seats_differ,
  count(*) FILTER (WHERE p < list_p * 0.9) price_more_than_10pct_below_list,
  count(*) FILTER (WHERE p <> list_p) price_not_list
FROM chk GROUP BY 1;
