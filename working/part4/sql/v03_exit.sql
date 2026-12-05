-- V03 Exit-value view (Anthony's framing, not Maya's). Run from ledgerline-case/:
--   duckdb -readonly dataroom.duckdb -c ".read part4/sql/v03_exit.sql"
-- Rules (rev. 4 Dec 2026, after REVIEW_DECK.md):
--   * Enterprise value is cash-free and debt-free, so the working-capital cash the desks release is NOT in EV.
--     It is shown on its own line, "cash, once (working capital, not multiplied)".
--   * Only recurring ARR (x ARR multiple) and recurring EBITDA (x EBITDA multiple) make up EV added.
--   * Freed hours reach EBITDA at 0% in every case (A3): flat headcount, no planned hires to avoid, no one is cut.
--     A 25% hours-to-EBITDA share is shown only as a separate ASSUMED upside line.
.output /dev/null
.read part4/sql/v02_modules.sql
.output
.mode markdown
CREATE OR REPLACE TEMP TABLE x AS
SELECT scenario, arr_mult, ebitda_mult, hours_upside,
  coll_cash + disp_cash + disp_one_time_cost                                   AS cash_once,
  (coll_hours_value_yr + disp_hours_value_yr + lead_hours_value_yr + renew_hours_value_yr) AS hours_value_yr,
  (coll_hours_value_yr + disp_hours_value_yr + lead_hours_value_yr + renew_hours_value_yr) * hours_to_ebitda AS hours_to_ebitda_yr,
  coll_bad_debt_yr, run_cost_yr,
  (coll_hours_value_yr + disp_hours_value_yr + lead_hours_value_yr + renew_hours_value_yr) * hours_to_ebitda
     + coll_bad_debt_yr + run_cost_yr                                          AS ebitda_uplift_yr,
  lead_arr, renew_arr, lead_arr + renew_arr                                    AS arr_added
FROM r;

CREATE OR REPLACE TEMP TABLE ev AS
SELECT scenario, arr_mult, ebitda_mult,
  arr_added*arr_mult + ebitda_uplift_yr*ebitda_mult                            AS ev_added,
  cash_once,
  hours_value_yr*hours_upside*ebitda_mult                                      AS hours_upside_ev
FROM x;

-- Bridge components per scenario (EV excludes cash; cash and the hours upside are separate lines)
SELECT x.scenario, x.arr_mult, x.ebitda_mult,
  round(lead_arr*x.arr_mult) lead_arr_ev, round(renew_arr*x.arr_mult) renew_arr_ev,
  round(hours_to_ebitda_yr*x.ebitda_mult) hours_ev, round(coll_bad_debt_yr*x.ebitda_mult) bad_debt_ev, round(run_cost_yr*x.ebitda_mult) run_cost_ev,
  round(ev_added) ev_added,
  round(ev.cash_once) cash_once_separate,
  round(hours_upside_ev) hours_upside_ev_assumed,
  round(ev_added + hours_upside_ev) ev_with_hours_upside,
  round(arr_added) arr_added, round(ebitda_uplift_yr) ebitda_uplift_yr, round(hours_value_yr) hours_value_yr
FROM x JOIN ev USING (scenario) ORDER BY 1;

-- Why the low case is negative: running cost is recurring, so it is multiplied; the cash is not
SELECT scenario, round(run_cost_yr*ebitda_mult) run_cost_at_multiple, round(cash_once) cash_once_not_multiplied,
       round(arr_added*arr_mult + coll_bad_debt_yr*ebitda_mult) recurring_adds_at_multiple
FROM x ORDER BY 1;

-- Context: EV added as a share of an illustrative EV (ARR x multiple, ASSUMED) and ARR as a share of the draft plan gap
SELECT x.scenario, round(8529288*x.arr_mult) illustrative_ev_on_arr,
  round(100.0*ev_added/(8529288*x.arr_mult),2) ev_add_pct_of_ev,
  round(100.0*arr_added/770712,1) arr_share_of_draft_plan_gap_pct
FROM x JOIN ev USING (scenario) ORDER BY 1;

-- Sensitivity (base assumptions): EV added across ARR multiple x EBITDA multiple (cash excluded)
SELECT am arr_mult, em ebitda_mult,
  round(arr_added*am + ebitda_uplift_yr*em) ev_added
FROM x, (VALUES (2.0),(3.0),(4.0)) a(am), (VALUES (8.0),(10.0),(12.0)) e(em)
WHERE scenario='2 base' ORDER BY 1,2;

-- Split of EV added into ARR and EBITDA parts; and the non-disputed overdue after the Collections Desk
SELECT x.scenario, round(arr_added*x.arr_mult) arr_part, round(ebitda_uplift_yr*x.ebitda_mult) ebitda_part,
       round(250997 - r.coll_cash) nondisputed_after
FROM x JOIN r USING (scenario) ORDER BY 1;
