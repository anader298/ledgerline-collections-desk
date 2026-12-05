-- R03 ARR movements by year and the 2026 monthly run rate.
.mode markdown
SELECT year(month) yr, sum(new_arr) new_arr, sum(expansion_arr) expansion, sum(contraction_arr) contraction,
       sum(churned_arr) churned, sum(churned_customers) churned_customers
FROM finance.arr_movements_monthly GROUP BY 1 ORDER BY 1;
SELECT round(avg(churned_arr)) churn_per_month, round(avg(contraction_arr)) contraction_per_month,
       round(avg(expansion_arr)) expansion_per_month
FROM finance.arr_movements_monthly WHERE month >= DATE '2026-01-01';
