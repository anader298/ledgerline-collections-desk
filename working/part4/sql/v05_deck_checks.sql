-- V05 Checks behind figures the 4 Dec review asked to fix. Run from ledgerline-case/:
--   duckdb -readonly dataroom.duckdb -c ".read part4/sql/v05_deck_checks.sql"
.output /dev/null
.read part4/sql/v03_exit.sql
.output
.mode markdown
-- (a) Overdue bridge, Oct 2026 (slide 4): ledger overdue less payments received but not yet matched = overdue after matching
SELECT overdue_ledger, paid_not_yet_matched, overdue_ledger - paid_not_yet_matched bridged, overdue_after_matching,
       (overdue_ledger - paid_not_yet_matched) = overdue_after_matching foots
FROM 'tool/build/out/eval_maya_monthly.parquet' WHERE month = '2026-10';
-- (b) Board measure 1: Maya's target (a third off October) vs the base case (slides 2, 15)
SELECT round(m.overdue*2/3) target_third_off, round(m.overdue - r.coll_cash - r.disp_cash) base_case_overdue,
       round(m.overdue - r.coll_cash - r.disp_cash) - round(m.overdue*2/3) base_minus_target
FROM m, r WHERE r.scenario = '2 base';
-- (c) Draft 2027 plan gap (ESTIMATE: $9.3M is Maya's draft, VP Finance to confirm) and the desks' share
SELECT 9300000 - m.arr draft_gap, round(r.lead_arr + r.renew_arr) arr_added_base,
       round(100.0*(r.lead_arr + r.renew_arr)/(9300000 - m.arr),1) share_of_gap_pct
FROM m, r WHERE r.scenario = '2 base';
-- (d) Hours: finance after, two methods (tool docs: Marcus 1.62 + Dana's added calls 0.43; old deck: Marcus + Dana's total 0.78)
SELECT m.marcus_h, m.dana_h dana_added_calls, m.dana_total_h, round(m.marcus_h + m.dana_h,2) fin_after_tool_docs,
       round(m.marcus_h + m.dana_total_h,2) fin_after_old_deck,
       round(m.fin1_h + m.fin2_h - (m.marcus_h + m.dana_h),2) fin_freed_tool_docs
FROM m;
-- (e) Base-case EV with and without the parts the review challenged (cash out of EV, hours at 0%)
SELECT ev.scenario, round(ev_added) ev_added, round(ev.cash_once) cash_separate, round(hours_upside_ev) hours_upside_assumed,
       round(ev_added + hours_upside_ev) ev_if_hours_upside
FROM ev ORDER BY 1;
-- (f) Low case: why negative
SELECT round(run_cost_yr*ebitda_mult) running_cost_at_8x, round(cash_once) cash_not_multiplied FROM x WHERE scenario = '1 low';
