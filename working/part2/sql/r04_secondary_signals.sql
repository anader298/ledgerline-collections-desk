-- R04 Other signals on the same renewals (with usage data): NPS detractor in prior year, unpaid invoice at T-90.
.mode markdown
WITH ends AS (SELECT k.customer_id, k.term_end, k.arr FROM customers.contracts k
              WHERE k.term_end BETWEEN DATE '2025-01-01' AND DATE '2026-10-31' AND k.arr > 0),
o AS (SELECT e.*, (c.status='churned' AND c.churn_date BETWEEN e.term_end-31 AND e.term_end+62) ch,
  (SELECT active_users*1.0/nullif(seats_licensed,0) FROM product.usage_monthly u WHERE u.customer_id=e.customer_id
     AND u.month=date_trunc('month',e.term_end)-INTERVAL 3 MONTH) util3,
  (SELECT min(score) FROM support.nps_responses n WHERE n.customer_id=e.customer_id
     AND n.responded_on BETWEEN e.term_end-365 AND e.term_end-90) nps_min,
  (SELECT count(*) FROM finance.invoices i WHERE i.customer_id=e.customer_id AND i.due_date < e.term_end-90
     AND (i.paid_date IS NULL OR i.paid_date > e.term_end-90)) unpaid_t90
  FROM ends e JOIN customers.customers c USING (customer_id))
SELECT 'NPS detractor (<=6) in prior year' signal, count(*) FILTER (WHERE nps_min<=6) n,
       round(100.0*avg(ch::INT) FILTER (WHERE nps_min<=6),1) churn_pct FROM o WHERE util3 IS NOT NULL
UNION ALL SELECT 'unpaid invoice at T-90', count(*) FILTER (WHERE unpaid_t90>0),
       round(100.0*avg(ch::INT) FILTER (WHERE unpaid_t90>0),1) FROM o WHERE util3 IS NOT NULL
UNION ALL SELECT 'all renewals with usage data', count(*), round(100.0*avg(ch::INT),1) FROM o WHERE util3 IS NOT NULL;
