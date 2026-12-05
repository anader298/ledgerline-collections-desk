-- V01 Baselines from the data room and the replay outputs. Run from ledgerline-case/:
--   duckdb -readonly dataroom.duckdb -c ".read part4/sql/v01_baselines.sql"
.mode markdown
-- (a) Financial base at 31 Oct 2026: ARR, TTM revenue, TTM EBITDA, AR, cash, bad debt
WITH pl AS (
  SELECT sum(amount) FILTER (WHERE line='Total revenue') rev_ttm,
         sum(amount) FILTER (WHERE line='EBITDA') ebitda_ttm,
         sum(amount) FILTER (WHERE line='Bad debt expense') bad_debt_ttm
  FROM finance.pnl_monthly WHERE month BETWEEN DATE '2025-11-01' AND DATE '2026-10-01'),
bs AS (SELECT accounts_receivable ar, cash FROM finance.balance_sheet_monthly WHERE month = DATE '2026-10-01'),
arr AS (SELECT closing_arr FROM finance.arr_movements_monthly WHERE month = DATE '2026-10-01')
SELECT arr.closing_arr arr_oct26, pl.rev_ttm, pl.ebitda_ttm, round(100.0*pl.ebitda_ttm/pl.rev_ttm,1) ebitda_margin_pct,
       pl.bad_debt_ttm, bs.ar ar_oct26, bs.cash cash_oct26,
       round(bs.ar / pl.rev_ttm * 365, 1) dso_days
FROM pl, bs, arr;

-- (b) ARR bridge, trailing 12 months (Nov 2025 to Oct 2026), and NRR / GRR from the movements
SELECT min(opening_arr) FILTER (WHERE month = DATE '2025-11-01') opening_arr,
       sum(new_arr) new_arr_ttm, sum(expansion_arr) expansion_ttm, sum(contraction_arr) contraction_ttm,
       sum(churned_arr) churned_ttm, max(closing_arr) FILTER (WHERE month = DATE '2026-10-01') closing_arr,
       round(100.0*(min(opening_arr) FILTER (WHERE month = DATE '2025-11-01') + sum(expansion_arr) - sum(contraction_arr) - sum(churned_arr))
             / min(opening_arr) FILTER (WHERE month = DATE '2025-11-01'), 1) nrr_movements_pct,
       round(100.0*(min(opening_arr) FILTER (WHERE month = DATE '2025-11-01') - sum(contraction_arr) - sum(churned_arr))
             / min(opening_arr) FILTER (WHERE month = DATE '2025-11-01'), 1) grr_movements_pct
FROM finance.arr_movements_monthly WHERE month BETWEEN DATE '2025-11-01' AND DATE '2026-10-01';

-- (c) Draft 2027 plan (COO, 11:08, NOT signed off; VP Finance to confirm): about 10% growth, about $9.3M ARR, flat headcount
SELECT 8529288 arr_oct26, 9300000 draft_plan_arr_2027, 9300000 - 8529288 net_new_arr_needed,
       round(100.0*(9300000 - 8529288)/8529288, 1) growth_needed_pct;

-- (d) Month-end overdue after matching, Oct 2026 (replay output) and disputed dollars
SELECT m.overdue_after_matching, d.disputed_dollars, m.overdue_after_matching - d.disputed_dollars non_disputed,
       round(100.0*d.disputed_dollars/m.overdue_after_matching,1) disputed_share_pct, m.yoy_pct, m.paid_not_yet_matched,
       round(m.overdue_after_matching*2/3) target_third_off
FROM 'tool/build/out/eval_maya_monthly.parquet' m JOIN 'tool/build/out/eval_maya_disputed.parquet' d USING (month)
WHERE month = '2026-10';

-- (e) Salaries used to value hours (people.employees, current base). Hourly = base / 2080 (ASSUMED 40 h x 52 wk), loaded x 1.25 (ASSUMED, as part2/00_choice_npv.md)
SELECT name, title, base_salary_usd, round(base_salary_usd/2080.0,2) usd_h, round(base_salary_usd*1.25/2080.0,2) usd_h_loaded
FROM people.employees WHERE end_date IS NULL AND name IN ('Priya Nair','Marcus Bell','Dana Ruiz','Jules Tan','Daniel Banerjee','Ana Duarte')
UNION ALL
SELECT 'Account managers (avg of 4)', 'Account Manager', round(avg(base_salary_usd)), round(avg(base_salary_usd)/2080.0,2), round(avg(base_salary_usd)*1.25/2080.0,2)
FROM people.employees WHERE end_date IS NULL AND title='Account Manager'
UNION ALL
SELECT 'Engineers (avg, non-manager)', 'Engineer', round(avg(base_salary_usd)), round(avg(base_salary_usd)/2080.0,2), round(avg(base_salary_usd)*1.25/2080.0,2)
FROM people.employees WHERE end_date IS NULL AND title IN ('Engineer','Senior Engineer');

-- (f) Lead to opportunity by first-response time (part2/sql/r06 logic): the data show no speed effect
SELECT CASE WHEN first_response_at IS NULL THEN '4 never answered'
            WHEN date_diff('hour',created_at,first_response_at) < 4 THEN '1 under 4h'
            WHEN date_diff('hour',created_at,first_response_at) < 24 THEN '2 4 to 24h' ELSE '3 24h+' END response,
       count(*) leads, round(100.0*count(opportunity_id)/count(*),1) to_opportunity_pct
FROM sales.leads WHERE disqualified_reason IS NULL OR disqualified_reason NOT ILIKE '%spam%'
GROUP BY 1 ORDER BY 1;

-- (g) Inbound opportunities created from leads, Jan to Oct 2026, annualised (base for lead-to-opportunity % change)
SELECT count(*) FILTER (WHERE opportunity_id IS NOT NULL) opps_jan_oct, round(count(*) FILTER (WHERE opportunity_id IS NOT NULL)*12/10.0,1) opps_annualised
FROM sales.leads WHERE created_at >= DATE '2026-01-01' AND created_at < DATE '2026-11-01';
