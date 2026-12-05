-- V02 Module value model: KPI % change and dollar effect per module, low / base / high.
-- Run from ledgerline-case/:  duckdb -readonly dataroom.duckdb -c ".read part4/sql/v02_modules.sql"
-- M = MEASURED (data room or replay output). A = ASSUMED (labelled, see part4/VALUE_MODEL.md section 2).
.mode markdown

-- Assumptions (A), one row per scenario
-- A3 hours_to_ebitda is 0 in every case (4 Dec rev.): the draft 2027 plan has flat headcount and no hiring budget
-- (MAYA_LOG 11:08; Master Plan "Additional hiring budget: None, per COO"), so there are no planned hires for freed
-- hours to avoid, and slide 11 says no one is cut. hours_upside (25%) is shown only as a separate ASSUMED upside line.
CREATE OR REPLACE TEMP TABLE a AS SELECT * FROM (VALUES
 -- scenario, coll_cut, disp_collect, hours_to_ebitda, hours_upside, bad_debt_cut, backlog_opps, renew_save, cs3_hours_saved, arr_mult, ebitda_mult
 ('1 low',  0.10, 0.25, 0.00, 0.25, 0.00,  0.0, 0.000, 0.0, 2.0,  8.0),
 ('2 base', 0.25, 0.40, 0.00, 0.25, 0.10,  5.0, 0.156, 4.0, 3.0, 10.0),
 ('3 high', 0.40, 0.60, 0.00, 0.25, 0.25, 16.7, 0.300, 4.0, 4.0, 12.0)
) t(scenario, coll_cut, disp_collect, hours_to_ebitda, hours_upside, bad_debt_cut, backlog_opps, renew_save, cs3_hours_saved, arr_mult, ebitda_mult);

-- Measured inputs (M), with source
CREATE OR REPLACE TEMP TABLE m AS
WITH sal AS (SELECT name, base_salary_usd*1.25/2080.0 h FROM people.employees WHERE end_date IS NULL),
     -- Dana: only the calls of $5,000+ the desk adds (0.43 h), as tool/docs/one_pager.md and monday_brief.md state.
     -- Her total desk time in the replay is 0.78 h (dana_total_h); the other 0.35 h is review she does today anyway.
     mw AS (SELECT total_h_week_high marcus_h, dana_added_calls_h_week dana_h, dana_h_week dana_total_h FROM 'tool/build/out/eval_marcus_weekly.parquet' WHERE policy='tool_rules'),
     od AS (SELECT m.overdue_after_matching overdue, d.disputed_dollars disputed
            FROM 'tool/build/out/eval_maya_monthly.parquet' m JOIN 'tool/build/out/eval_maya_disputed.parquet' d USING (month) WHERE month='2026-10'),
     fin AS (SELECT (SELECT accounts_receivable FROM finance.balance_sheet_monthly WHERE month=DATE '2026-10-01') ar,
                    (SELECT sum(amount) FROM finance.pnl_monthly WHERE line='Total revenue' AND month BETWEEN DATE '2025-11-01' AND DATE '2026-10-01') rev_ttm,
                    (SELECT sum(amount) FROM finance.pnl_monthly WHERE line='Bad debt expense' AND month BETWEEN DATE '2025-11-01' AND DATE '2026-10-01') bad_debt_ttm,
                    (SELECT closing_arr FROM finance.arr_movements_monthly WHERE month=DATE '2026-10-01') arr,
                    (SELECT opening_arr FROM finance.arr_movements_monthly WHERE month=DATE '2025-11-01') opening_arr)
SELECT od.overdue, od.disputed, od.overdue - od.disputed nondisputed, fin.ar, fin.rev_ttm, fin.bad_debt_ttm, fin.arr, fin.opening_arr,
  mw.marcus_h, mw.dana_h, mw.dana_total_h,
  16.0 fin1_h, 7.0 fin2_h,                     -- processes.md FIN-1, FIN-2: "about N hours a week across the team", self-estimates
  22.0 sal1_h, 1.3 + 1.3 jules_after_h,        -- processes.md SAL-1 "about 22 hours a week across the team" (self-estimate); EVAL_SAL1 headline (1.3 h checks + 1.3 h non-form leads)
  6.0 cs3_h,                                   -- processes.md CS-3
  16.9 first_resp_today_h, 1.0 first_resp_after_h,  -- EVAL_SAL1 headline, Jan to Aug replay, supervised
  172.8 inbound_opps_year,                     -- v01 (g): 144 opps Jan to Oct 2026, annualised
  3624.0 arr_per_opp,                          -- part3/sql/s08: expected ARR per new-business opp (events, partners, outbound)
  343692.0 flagged_churn_arr,                  -- EVAL_PART2.md: churned while flagged red, replay of 12 month-ends
  446712.0 all_churn_arr,                      -- EVAL_PART2.md: all churned ARR in the replay
  37.0 dispute_days_today, 14.0 dispute_clock_days, -- monday_brief_detail.md (median 37 days, no fix) and the 14-day clock
  (16 + 25)/60.0 disp_added_marcus_h,          -- MAYA_LOG 08:48 (new disputes about 16 min/wk); monday_brief_detail FIN-6 note 25 min/wk
  14*20/60.0 disp_backlog_h,                   -- part3/sql/d09: 14 reissues x 20 min (A: 20 min each)
  (SELECT h FROM sal WHERE name='Priya Nair') priya, (SELECT h FROM sal WHERE name='Marcus Bell') marcus,
  (SELECT h FROM sal WHERE name='Dana Ruiz') dana, (SELECT h FROM sal WHERE name='Jules Tan') jules,
  (SELECT avg(base_salary_usd)*1.25/2080.0 FROM people.employees WHERE end_date IS NULL AND title='Account Manager') am,
  (SELECT avg(base_salary_usd)*1.25/2080.0 FROM people.employees WHERE end_date IS NULL AND title IN ('Engineer','Senior Engineer')) eng
FROM od, fin, mw;

-- Per-scenario module results
CREATE OR REPLACE TEMP TABLE r AS
SELECT a.*,
  -- Collections Desk (FIN-1 + FIN-2)
  m.nondisputed*coll_cut                                   AS coll_cash,
  m.fin1_h + m.fin2_h - (m.marcus_h + m.dana_h)            AS coll_hours_freed_wk,
  52*(m.fin1_h*m.priya + m.fin2_h*m.marcus - m.marcus_h*m.marcus - m.dana_h*m.dana) AS coll_hours_value_yr,
  m.bad_debt_ttm*bad_debt_cut                              AS coll_bad_debt_yr,
  -- Dispute handoff
  m.disputed*disp_collect                                  AS disp_cash,
  -52*m.disp_added_marcus_h*m.marcus                       AS disp_hours_value_yr,
  -m.disp_backlog_h*m.priya                                AS disp_one_time_cost,
  -- Lead Desk (SAL-1)
  m.sal1_h - m.jules_after_h                               AS lead_hours_freed_wk,
  52*(m.sal1_h - m.jules_after_h)*m.jules                  AS lead_hours_value_yr,
  backlog_opps*m.arr_per_opp                               AS lead_arr,
  -- Renewals pilot (CS-3)
  m.flagged_churn_arr*renew_save                           AS renew_arr,
  52*cs3_hours_saved*m.am                                  AS renew_hours_value_yr,
  -- Running cost: 3 desks x 2 engineering h/wk + $50/month each (A, part2/00_choice_npv.md)
  -(3*(52*2*m.eng + 12*50))                                AS run_cost_yr
FROM a, m;

SELECT 'measured inputs' t, * FROM m;

-- KPI table: before, after, % change against Ledgerline's own baseline
SELECT scenario,
  round(100.0*-coll_cash/m.overdue,1)                          AS coll_overdue_pct,
  round(100.0*-disp_cash/m.disputed,1)                         AS disp_disputed_pct,
  round(100.0*-(coll_cash+disp_cash)/m.overdue,1)              AS overdue_total_pct,
  round(m.overdue - coll_cash - disp_cash)                     AS overdue_after,
  round(m.disputed - disp_cash)                                AS disputed_after,
  round(m.ar/m.rev_ttm*365,1)                                  AS dso_before,
  round((m.ar - coll_cash - disp_cash)/m.rev_ttm*365,1)        AS dso_after,
  round(100.0*-(coll_cash+disp_cash)/m.ar,1)                   AS dso_pct,
  round(100.0*backlog_opps/m.inbound_opps_year,1)              AS lead_opps_pct,
  round(renew_arr)                                             AS renew_arr_kept,
  -- NRR uplift on OPENING ARR (Nov 2025, $8,065,920), the base NRR itself uses (v01 b)
  round(100.0*renew_arr/m.opening_arr,2)                       AS nrr_pp_added,
  -- base NRR unrounded (96.97%, v01 b), so the 1-dp result is not off by the rounding of 97.0
  round((SELECT 100.0*(min(opening_arr) FILTER (WHERE month = DATE '2025-11-01') + sum(expansion_arr) - sum(contraction_arr) - sum(churned_arr))
                / min(opening_arr) FILTER (WHERE month = DATE '2025-11-01')
         FROM finance.arr_movements_monthly WHERE month BETWEEN DATE '2025-11-01' AND DATE '2026-10-01')
        + 100.0*renew_arr/m.opening_arr,1)                    AS nrr_after
FROM r, m ORDER BY 1;

-- Fixed (scenario-free) KPI changes, all MEASURED in the replays except CS-3 hours
SELECT round(m.fin1_h+m.fin2_h,1) fin_h_before, round(m.marcus_h+m.dana_h,2) fin_h_after, round(m.marcus_h+m.dana_total_h,2) fin_h_after_dana_total,
       round(100.0*((m.marcus_h+m.dana_h)-(m.fin1_h+m.fin2_h))/(m.fin1_h+m.fin2_h),1) fin_h_pct,
       m.sal1_h jules_h_before, m.jules_after_h jules_h_after, round(100.0*(m.jules_after_h-m.sal1_h)/m.sal1_h,1) jules_h_pct,
       m.first_resp_today_h, m.first_resp_after_h, round(100.0*(m.first_resp_after_h-m.first_resp_today_h)/m.first_resp_today_h,1) first_resp_pct,
       round(100.0*(m.dispute_clock_days-m.dispute_days_today)/m.dispute_days_today,1) dispute_age_pct,
       round(100.0*m.flagged_churn_arr/m.all_churn_arr,1) churn_arr_caught_pct, round(100.0*28/35,1) churn_count_caught_pct,
       round(100.0*(2-6)/6.0,1) cs3_h_pct_target,
       round(100.0*(0-11)/11.0,1) payers_chased_pct_vs_lead_v0, round(82.3-74.1,1) auto_share_pp_vs_lead_v0
FROM m;

-- Dollar table per module (one-time cash; recurring $/yr; ARR)
SELECT scenario,
  round(coll_cash) coll_cash_once, round(coll_hours_value_yr) coll_hours_yr, round(coll_bad_debt_yr) coll_bad_debt_yr,
  round(disp_cash) disp_cash_once, round(disp_hours_value_yr) disp_hours_yr, round(disp_one_time_cost) disp_once_cost,
  round(lead_hours_value_yr) lead_hours_yr, round(lead_arr) lead_arr,
  round(renew_hours_value_yr) renew_hours_yr, round(renew_arr) renew_arr,
  round(run_cost_yr) run_cost_yr
FROM r ORDER BY 1;

-- Hours footing (base): parts and totals computed here, so the deck's total equals the sum of its parts
SELECT round(coll_hours_freed_wk,2) coll_h_freed_wk,
       round(-m.disp_added_marcus_h,2) disp_h_added_wk,
       round(lead_hours_freed_wk,2) lead_h_freed_wk,
       round(coll_hours_freed_wk - m.disp_added_marcus_h + lead_hours_freed_wk,2) net_h_freed_wk,
       round(m.fin1_h+m.fin2_h+m.sal1_h,1) h_before_fin_lead,
       round(m.marcus_h+m.dana_h+m.jules_after_h,2) h_after_fin_lead,
       round(100.0*((m.marcus_h+m.dana_h+m.jules_after_h)-(m.fin1_h+m.fin2_h+m.sal1_h))/(m.fin1_h+m.fin2_h+m.sal1_h),1) h_pct_fin_lead,
       round(coll_hours_value_yr) coll_val, round(disp_hours_value_yr) disp_val, round(lead_hours_value_yr) lead_val, round(renew_hours_value_yr) renew_val,
       round(coll_hours_value_yr+disp_hours_value_yr+lead_hours_value_yr+renew_hours_value_yr) hours_val_total,
       round(coll_hours_value_yr+disp_hours_value_yr+lead_hours_value_yr) hours_val_measured_parts
FROM r, m WHERE scenario='2 base';
