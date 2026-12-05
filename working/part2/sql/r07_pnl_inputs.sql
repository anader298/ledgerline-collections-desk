-- R07 NPV inputs: TTM P&L lines and average salary by department.
.mode markdown
SELECT line, sum(amount) ttm FROM finance.pnl_monthly WHERE month >= DATE '2025-11-01'
  AND line IN ('Total revenue','Gross profit','EBITDA','Bad debt expense') GROUP BY 1;
SELECT department, count(*) n, round(avg(base_salary_usd)) avg_salary FROM people.employees
WHERE end_date IS NULL GROUP BY 1 ORDER BY 2 DESC;
