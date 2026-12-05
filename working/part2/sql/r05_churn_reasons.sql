-- R05 Churn reasons since 2025.
.mode markdown
SELECT churn_reason, count(*) n FROM customers.customers
WHERE status='churned' AND churn_date >= DATE '2025-01-01' GROUP BY 1 ORDER BY 2 DESC;
