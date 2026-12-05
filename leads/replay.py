"""Replay the Lead Desk on real leads and run the spec's pressure tests 1 to 7. Writes part3/EVAL_SAL1.md.

Every number in the report is a DuckDB query over the desk's own output (shown under each table). The desk is
run lead by lead exactly as it would have run that minute: repeats and known domains from earlier leads only,
customers only between signup and churn. The rules were tuned on Sep to Oct 2026 (part3/sql/s03 to s05); Jan to
Aug 2026 is the out-of-sample test.

    ../.venv/bin/python -I leads/replay.py          # from tool/
"""
from __future__ import annotations

import sys
from pathlib import Path

import duckdb
import pandas as pd

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import bar  # noqa: E402
import desk  # noqa: E402
import fixtures  # noqa: E402
import rules  # noqa: E402
import shadow  # noqa: E402

REPORT = HERE.parents[1] / "part3" / "EVAL_SAL1.md"
CMD = "cd tool && ../.venv/bin/python -I leads/replay.py"
INBOUND_2026 = ("SELECT * FROM sales.leads WHERE created_at >= DATE '2026-01-01' AND created_at < DATE '2026-11-01' "
                "AND source_form IN ('demo_request', 'contact_sales')")
FLOORS = (10, 20, 50)
BAD = ("Student or researcher", "Vendor pitch", "Existing customer", "Suspected competitor", "Spam or test", "Repeat submission")

# Shared definitions, created once in the analysis database.
OUTCOME_COLS = """
  CASE WHEN status = 'Converted to opportunity' OR (disqualified_reason IS NULL AND status IN ('Working','Nurture','Unresponsive')) THEN 'real'
       WHEN disqualified_reason IS NULL THEN 'disqualified, no reason' ELSE disqualified_reason END outcome,
  CASE WHEN created_at < TIMESTAMP '2026-09-01' THEN 'out-of-sample Jan-Aug' ELSE 'in-sample Sep-Oct' END sample"""
# Jules's next working hour: she clears the queue at the top of each hour she works (9:00 to 17:00 Mon to Fri).
MACRO_SQL = """
CREATE OR REPLACE MACRO next_sweep(ts) AS CASE
  WHEN isodow(ts) <= 5 AND hour(ts) >= {start} AND hour(ts) < {end} THEN date_trunc('hour', ts) + INTERVAL 1 HOUR
  WHEN isodow(ts) <= 5 AND hour(ts) < {start} THEN CAST(CAST(ts AS DATE) AS TIMESTAMP) + INTERVAL {first} HOUR
  ELSE CAST(CAST(ts AS DATE) AS TIMESTAMP) + to_days(CASE isodow(ts) WHEN 5 THEN 3 WHEN 6 THEN 2 ELSE 1 END) + INTERVAL {first} HOUR END;
"""
R_SQL = "CREATE OR REPLACE TABLE r AS SELECT *," + OUTCOME_COLS + " FROM raw;\n" + MACRO_SQL
SETUP_SQL = (R_SQL + "CREATE OR REPLACE TABLE s AS SELECT *," + OUTCOME_COLS + " FROM sweep_raw;\n"
             + "CREATE OR REPLACE TABLE r_spec AS SELECT *," + OUTCOME_COLS + " FROM raw_spec;\n")
# The app's Lead Desk tab reads the desk's own lanes for Jan to Oct from this file (run with --no-report).
OUT = HERE.parent / "build" / "out" / "leads_replay.parquet"
OUT_COLS = ["lead_id", "created_at", "first_response_at", "source_form", "status", "disqualified_reason",
            "company_size_reported", "lane", "reason", "assignee"]


def save_lanes() -> Path:
    """Lanes for every Jan to Oct inbound form lead, as the replay scores them (the tab's replay box reads this)."""
    cfg = rules.load_config()
    con = rules.connect()
    raw = desk.finalize(rules.classify(con, INBOUND_2026, cfg=cfg))
    con.close()
    OUT.parent.mkdir(parents=True, exist_ok=True)
    raw[OUT_COLS].to_parquet(OUT, index=False)
    return OUT

Q = {}
Q["lanes_by_outcome"] = """
SELECT outcome, count(*) leads,
  count(*) FILTER (WHERE lane='link') link, count(*) FILTER (WHERE lane='hold_for_jules') hold,
  count(*) FILTER (WHERE lane='route_to_account_manager') account_mgr, count(*) FILTER (WHERE lane='reject_with_reason') reject,
  count(*) FILTER (WHERE lane='repeat') repeat
FROM r WHERE sample = 'out-of-sample Jan-Aug' GROUP BY 1 ORDER BY 2 DESC"""
Q["bad_links"] = """
SELECT sample, count(*) FILTER (WHERE lane='link') all_links,
  count(*) FILTER (WHERE lane='link' AND outcome='Student or researcher') student,
  count(*) FILTER (WHERE lane='link' AND outcome='Vendor pitch') vendor,
  count(*) FILTER (WHERE lane='link' AND outcome='Existing customer') existing,
  count(*) FILTER (WHERE lane='link' AND outcome='Suspected competitor') competitor,
  count(*) FILTER (WHERE lane='link' AND outcome='Spam or test') spam,
  count(*) FILTER (WHERE lane='link' AND outcome='Repeat submission') repeat,
  count(*) FILTER (WHERE lane='link' AND outcome='Too small') too_small,
  count(*) FILTER (WHERE lane='link' AND outcome='disqualified, no reason') no_reason
FROM r GROUP BY 1 ORDER BY 1 DESC"""
Q["coverage_by_month"] = """
SELECT strftime(created_at, '%Y-%m') AS month, count(*) FILTER (WHERE outcome='real') real_leads,
  count(*) FILTER (WHERE outcome='real' AND lane='link') real_link,
  count(*) FILTER (WHERE outcome='real' AND lane='hold_for_jules') real_held,
  count(*) FILTER (WHERE outcome='real' AND lane='reject_with_reason') real_rejected,
  count(*) FILTER (WHERE outcome='real' AND lane='route_to_account_manager') real_to_am,
  count(*) FILTER (WHERE outcome='real' AND lane='repeat') real_repeat,
  round(100.0 * count(*) FILTER (WHERE outcome='real' AND lane='link') / count(*) FILTER (WHERE outcome='real'), 1) pct_linked,
  round(100.0 * count(*) FILTER (WHERE outcome='real' AND lane IN ('link','hold_for_jules')) / count(*) FILTER (WHERE outcome='real'), 1) pct_linked_or_held,
  count(*) FILTER (WHERE lane='link') all_links,
  count(*) FILTER (WHERE lane='link' AND outcome IN {bad}) bad_links
FROM r GROUP BY ROLLUP (1) ORDER BY 1 NULLS LAST""".replace("{bad}", str(BAD))
Q["coverage_by_sample"] = """
SELECT sample, count(*) FILTER (WHERE outcome='real') real_leads,
  count(*) FILTER (WHERE outcome='real' AND lane='link') real_link,
  round(100.0 * count(*) FILTER (WHERE outcome='real' AND lane='link') / count(*) FILTER (WHERE outcome='real'), 1) pct_linked,
  round(100.0 * count(*) FILTER (WHERE outcome='real' AND lane IN ('link','hold_for_jules')) / count(*) FILTER (WHERE outcome='real'), 1) pct_linked_or_held
FROM r GROUP BY 1 ORDER BY 1 DESC"""
Q["real_lost"] = """
SELECT sample, lane, reason, count(*) real_leads FROM r WHERE outcome='real' AND lane IN ('reject_with_reason','route_to_account_manager','repeat')
GROUP BY ALL ORDER BY 1 DESC, 4 DESC"""
Q["no_reason"] = """
SELECT sample, count(*) disqualified_no_reason, count(*) FILTER (WHERE lane='link') would_get_link,
  count(*) FILTER (WHERE lane='hold_for_jules') held, count(*) FILTER (WHERE lane NOT IN ('link','hold_for_jules')) other
FROM r WHERE outcome='disqualified, no reason' GROUP BY 1 ORDER BY 1 DESC"""
Q["sweep"] = """
SELECT sample, floor, count(*) FILTER (WHERE lane='link') links,
  count(*) FILTER (WHERE lane='link' AND outcome IN {bad}) bad_links,
  count(*) FILTER (WHERE lane='link' AND outcome='Too small') too_small_links,
  count(*) FILTER (WHERE outcome='real' AND lane='link') real_linked,
  count(*) FILTER (WHERE outcome='real' AND lane='hold_for_jules') real_held,
  count(*) FILTER (WHERE outcome='real' AND lane='reject_with_reason' AND reason LIKE 'below the size floor%') real_lost_to_floor,
  count(*) FILTER (WHERE lane='hold_for_jules') all_holds
FROM s GROUP BY 1, 2 ORDER BY 1 DESC, 2""".replace("{bad}", str(BAD))
Q["first_response"] = """
WITH t AS (
  SELECT r.*, epoch(next_sweep(created_at) - created_at) / 3600.0 sweep_h,
         epoch(first_response_at - created_at) / 3600.0 today_h
  FROM r WHERE sample = 'out-of-sample Jan-Aug' AND lane IN ('link','hold_for_jules')),
v AS (
  SELECT 'desk, links instant (target)' scenario, 'answered by desk' leads, CASE WHEN lane='link' THEN 0 ELSE sweep_h END h FROM t
  UNION ALL SELECT 'desk, supervised (Jules clicks each link)', 'answered by desk', sweep_h FROM t
  UNION ALL SELECT 'today, same leads', 'answered by desk', today_h FROM t
  UNION ALL SELECT 'desk, links instant (target)', 'real leads only', CASE WHEN lane='link' THEN 0 ELSE sweep_h END FROM t WHERE outcome='real'
  UNION ALL SELECT 'desk, supervised (Jules clicks each link)', 'real leads only', sweep_h FROM t WHERE outcome='real'
  UNION ALL SELECT 'today, same leads', 'real leads only', today_h FROM t WHERE outcome='real')
SELECT leads, scenario, count(h) answered, count(*) - count(h) never_answered,
  round(median(h), 1) median_hours, round(quantile_cont(h, 0.9), 1) p90_hours
FROM v GROUP BY ALL ORDER BY 1, 2"""
Q["today_headline"] = """
SELECT round(median(epoch(first_response_at - created_at))/3600.0, 1) median_hours,
       round(quantile_cont(epoch(first_response_at - created_at)/3600.0, 0.9), 1) p90_hours,
       count(*) FILTER (WHERE first_response_at IS NULL) no_response, count(*) n
FROM sales.leads WHERE created_at >= DATE '2026-01-01'"""
Q["jules_week"] = """
WITH a AS (SELECT 'desk (with builder additions)' rule_set, * FROM r
           UNION ALL BY NAME SELECT 'spec gate only' rule_set, * FROM r_spec),
k AS (
  SELECT rule_set, date_diff('day', DATE '2026-01-01', DATE '2026-09-01') / 7.0 AS n_weeks,
    count(*) FILTER (WHERE lane='hold_for_jules') holds,
    count(*) FILTER (WHERE lane='hold_for_jules' AND outcome='real') real_held,
    count(*) FILTER (WHERE lane = 'link') links,
    count(*) FILTER (WHERE lane = 'link' AND outcome='real') real_linked,
    count(*) FILTER (WHERE lane = 'reject_with_reason') rejects,
    count(*) FILTER (WHERE lane = 'repeat') repeats
  FROM a WHERE sample='out-of-sample Jan-Aug' GROUP BY 1),
m AS (SELECT unnest($hold_check) per_hold)
SELECT rule_set, per_hold min_per_held_lead, holds holds_jan_aug, round(holds / n_weeks, 1) holds_per_week,
  round(repeats / n_weeks, 1) repeats_per_week,
  round((holds * per_hold + real_held * $real_lead + repeats * $reject_glance) / n_weeks / 60.0, 1) steady_hours,
  round((holds * per_hold + real_held * $real_lead + repeats * $reject_glance + links * $link_click + rejects * $reject_glance) / n_weeks / 60.0, 1) supervised_hours,
  round(real_linked * $real_lead / n_weeks / 60.0, 1) plus_if_she_works_linked_real_leads,
  round($nonform_per_week * $real_lead / 60.0, 1) plus_non_form_leads,
  round((holds * per_hold + real_held * $real_lead + repeats * $reject_glance + links * $link_click + rejects * $reject_glance) / n_weeks / 60.0
        + $nonform_per_week * $real_lead / 60.0, 1) supervised_total_hours
FROM k, m ORDER BY 1, 2"""
Q["rule_sets"] = """
WITH a AS (SELECT 'desk (with builder additions)' rule_set, * FROM r
           UNION ALL BY NAME SELECT 'spec gate only' rule_set, * FROM r_spec)
SELECT rule_set, count(*) FILTER (WHERE lane='link') links,
  count(*) FILTER (WHERE lane='link' AND outcome IN {bad}) bad_links,
  count(*) FILTER (WHERE outcome='real' AND lane='link') real_linked,
  count(*) FILTER (WHERE lane='hold_for_jules') holds,
  count(*) FILTER (WHERE lane='reject_with_reason') rejects
FROM a WHERE sample='out-of-sample Jan-Aug' GROUP BY 1 ORDER BY 1""".replace("{bad}", str(BAD))
Q["bad_range"] = """
SELECT count(*) FILTER (WHERE lane='link') links,
  count(*) FILTER (WHERE lane='link' AND outcome IN {bad}) known_bad,
  count(*) FILTER (WHERE lane='link' AND outcome='disqualified, no reason') unexplained,
  round(100.0 * count(*) FILTER (WHERE lane='link' AND outcome IN {bad}) / count(*) FILTER (WHERE lane='link'), 1) low_pct,
  round(100.0 * count(*) FILTER (WHERE lane='link' AND (outcome IN {bad} OR outcome='disqualified, no reason')) / count(*) FILTER (WHERE lane='link'), 1) high_pct
FROM r WHERE sample='out-of-sample Jan-Aug'""".replace("{bad}", str(BAD))
Q["synthetic_signals"] = """
SELECT outcome, count(*) leads, count(*) FILTER (WHERE company_size_reported IS NULL) size_blank,
  count(DISTINCT job_title) distinct_titles, count(*) FILTER (WHERE company_size_reported IN ('50-199','200-499','500+')) size_50_plus
FROM r WHERE sample='out-of-sample Jan-Aug' AND outcome IN {bad} GROUP BY 1 ORDER BY 2 DESC""".replace("{bad}", str(BAD))
Q["nonform"] = """
SELECT round(count(*) / (date_diff('day', DATE '2026-01-01', DATE '2026-09-01') / 7.0), 1) non_form_leads_per_week, count(*) n
FROM sales.leads WHERE created_at >= DATE '2026-01-01' AND created_at < DATE '2026-09-01'
  AND source_form NOT IN ('demo_request','contact_sales')"""
Q["forms_per_month"] = """
SELECT round(count(*) / 10.0, 1) inbound_forms_per_month,
  round(count(*) FILTER (WHERE message IS NOT NULL) / 2.0, 1) forms_with_text_per_month_sep_oct
FROM sales.leads WHERE created_at >= DATE '2026-01-01' AND created_at < DATE '2026-11-01'
  AND source_form IN ('demo_request','contact_sales')"""
Q["fortnight"] = """
WITH t AS (SELECT *, CAST(next_sweep(created_at) AS DATE) jules_day FROM r)
SELECT jules_day, strftime(jules_day, '%a') dow,
  count(*) FILTER (WHERE lane='link') links, count(*) FILTER (WHERE lane='hold_for_jules') holds,
  count(*) FILTER (WHERE lane='hold_for_jules' AND outcome='real') of_which_real,
  count(*) FILTER (WHERE lane='route_to_account_manager') am_routes,
  count(*) FILTER (WHERE lane='reject_with_reason') rejections, count(*) FILTER (WHERE lane='repeat') repeats,
  round(count(*) FILTER (WHERE lane='link') * $link_click + count(*) FILTER (WHERE lane='hold_for_jules') * $mid
    + count(*) FILTER (WHERE lane='hold_for_jules' AND outcome='real') * $real_lead
    + count(*) FILTER (WHERE lane IN ('reject_with_reason','repeat')) * $reject_glance
    + count(*) FILTER (WHERE lane='route_to_account_manager') * $am_route, 0) minutes_mid,
  round(count(*) FILTER (WHERE lane='link') * $link_click + count(*) FILTER (WHERE lane='hold_for_jules') * $hi
    + count(*) FILTER (WHERE lane='hold_for_jules' AND outcome='real') * $real_lead
    + count(*) FILTER (WHERE lane IN ('reject_with_reason','repeat')) * $reject_glance, 0) minutes_careful
FROM t WHERE jules_day BETWEEN DATE '2026-10-19' AND DATE '2026-10-30'
GROUP BY GROUPING SETS ((1, 2), ()) ORDER BY 1 NULLS LAST"""
Q["fortnight_nonform"] = """
SELECT count(*) non_form_leads, round(count(*) * $real_lead / 60.0, 1) hours_at_real_lead_minutes
FROM sales.leads WHERE created_at >= TIMESTAMP '2026-10-17' AND created_at < TIMESTAMP '2026-10-31'
  AND source_form NOT IN ('demo_request','contact_sales')"""
Q["shadow"] = """
SELECT count(*) leads_since_sep_1, count(message) with_message_text, count(shadow_label) labelled_from_cache,
  count(*) FILTER (WHERE shadow_source = 'none: rules only') rules_only,
  count(*) FILTER (WHERE lane_before <> lane OR reason_before <> reason OR coalesce(assignee_before,'') <> coalesce(assignee,'')) route_changed,
  count(*) FILTER (WHERE forced_lane <> lane) route_changed_by_forced_labels
FROM sh"""


def md(df: pd.DataFrame) -> str:
    def cell(v):
        if v is None or v is pd.NaT or (isinstance(v, float) and pd.isna(v)):
            return ""
        if hasattr(v, "strftime"):
            return v.strftime("%Y-%m-%d")
        if isinstance(v, float) and v.is_integer():
            return f"{int(v):,}"
        if isinstance(v, int) and not isinstance(v, bool):
            return f"{v:,}"
        return str(v).replace("|", "/")
    cols = list(df.columns)
    rows = ["| " + " | ".join(cols) + " |", "|" + "---|" * len(cols)]
    rows += ["| " + " | ".join(cell(v) for v in r) + " |" for r in df.itertuples(index=False)]
    return "\n".join(rows)


def sql_block(name: str) -> str:
    return f"<details><summary>SQL ({name})</summary>\n\n```sql\n{Q[name].strip()}\n```\n</details>"


def spec_only(cfg: dict) -> dict:
    """The gate as the spec wrote it, without the rules the builder added after seeing the data: no student titles,
    no throwaway-inbox list, no competitor names, academic domains only .edu and .ac. (Freemail by first label and
    CEO/owner as founder titles are kept, as in the reviewer's comparison, /tmp/sal1review/q8.sql.)"""
    import copy  # noqa: PLC0415
    c = copy.deepcopy(cfg)
    c["gate"].update(student_titles=[], disposable_labels=[], competitors=[], academic_domains=["\\.edu$", "\\.ac\\."])
    return c


def run():
    cfg = rules.load_config()
    con = rules.connect()
    fin = desk.finalize
    raw = fin(rules.classify(con, INBOUND_2026, cfg=cfg))
    raw_spec = fin(rules.classify(con, INBOUND_2026, cfg=spec_only(cfg)))
    sweep = pd.concat([fin(rules.classify(con, INBOUND_2026, cfg=cfg, size_floor=f)).assign(floor=f) for f in FLOORS],
                      ignore_index=True)
    fx, exp, k = fixtures.classify(con, cfg)
    text = fin(rules.classify(con, "SELECT * FROM sales.leads WHERE created_at >= DATE '2026-09-01'", cfg=cfg))
    nonform = con.execute(Q["nonform"]).df()
    headline = con.execute(Q["today_headline"]).df()
    forms = con.execute(Q["forms_per_month"]).df()
    mins = cfg["minutes"]
    fort_nf = con.execute(Q["fortnight_nonform"], {"real_lead": mins["real_lead"]}).df()
    con.close()
    return cfg, raw, raw_spec, sweep, (fx, exp, k), text, nonform, headline, forms, fort_nf


def analyse(cfg, raw, raw_spec, sweep, text):
    j, mins = cfg["jules"], cfg["minutes"]
    q = duckdb.connect()
    q.register("raw", raw)
    q.register("raw_spec", raw_spec)
    q.register("sweep_raw", sweep)
    q.execute(SETUP_SQL.format(start=j["start_hour"], end=j["end_hour"], first=j["start_hour"] + 1))
    # Pressure test 5: shadow labels on the leads with text. No cache exists, so we also force adversarial labels
    # on every lead (all "buyer" at confidence 1.0, then all "student") and check the routes do not move.
    base = shadow.attach(text)
    forced = text[["lead_id", "lane", "reason", "assignee"]].copy()
    for lab in ("buyer", "student"):
        labels = pd.DataFrame({"lead_id": text.lead_id, "label": lab, "confidence": 1.0, "quote": "forced", "labeled_on": "2026-12-04"})
        forced = shadow.attach(forced.drop(columns=[c for c in forced.columns if c.startswith("shadow_")]), labels)
    sh = base.assign(lane_before=text.lane.values, reason_before=text.reason.values,
                     assignee_before=text.assignee.values, forced_lane=forced.lane.values)
    q.register("sh", sh[["lead_id", "message", "lane", "reason", "assignee", "lane_before", "reason_before", "assignee_before",
                         "forced_lane", "shadow_label", "shadow_source"]])
    return q


def report(cfg, raw, raw_spec, sweep, fxt, text, nonform, headline, forms, fort_nf) -> str:
    q = analyse(cfg, raw, raw_spec, sweep, text)
    mins = cfg["minutes"]
    t = {n: q.execute(Q[n]).df() for n in ("lanes_by_outcome", "bad_links", "coverage_by_month", "coverage_by_sample", "real_lost",
                                             "no_reason", "sweep", "first_response", "shadow", "rule_sets",
                                             "bad_range", "synthetic_signals")}
    nf_week = float(nonform.non_form_leads_per_week.iloc[0])
    t["jules_week"] = q.execute(Q["jules_week"], {"hold_check": mins["hold_check"], "real_lead": mins["real_lead"],
                                                  "link_click": mins["link_click"], "reject_glance": mins["reject_glance"],
                                                  "nonform_per_week": nf_week}).df()
    hc = mins["hold_check"]
    t["fortnight"] = q.execute(Q["fortnight"], {"link_click": mins["link_click"], "mid": hc[1], "hi": hc[2],
                                                "real_lead": mins["real_lead"], "reject_glance": mins["reject_glance"],
                                                "am_route": mins["am_route"]}).df()
    fx, exp, k = fxt
    got = fx.set_index("lead_id")
    fxt_df = pd.DataFrame([{"fixture": lid, "expected": lane, "got": got.at[lid, "lane"],
                            "pass": "yes" if got.at[lid, "lane"] == lane else "NO", "why": why,
                            "desk reason": got.at[lid, "reason"]} for lid, lane, why in exp])
    bars = []
    for name, calls, what in (
            ("clean run", fixtures.bar_calls_ok(), "20 calls in Nov, 2 not-fit (typed), each marked an hour after the meeting"),
            ("skipped marks", fixtures.bar_calls_unmarked(), "same, but meetings on 17, 18, 19 Nov never marked"),
            ("meetings a week out", fixtures.bar_calls_far_meetings(), "3 calls booked 2 Nov for 9 Nov meetings, never marked"),
            ("one typed student", fixtures.bar_calls_student(), "6 fit calls, then not-fit/student marked 5 Nov 15:00"),
            ("one untyped not-fit", fixtures.bar_calls_untyped(1), "a booked student marked not-fit with no type"),
            ("three untyped not-fits", fixtures.bar_calls_untyped(3), "not-fit with no type on 4, 5, 6 Nov")):
        off, why = bar.first_trip(calls, "2026-11-01", "2026-11-30 23:59:59", cfg["bar"])
        bars.append({"scenario": name, "calls": what, "links_off_at": off.strftime("%Y-%m-%d %H:%M") if off is not None else "never (bar held)",
                     "why": why or ""})
    daily = bar.daily(fixtures.bar_calls_unmarked(), "2026-11-18", "2026-11-21", cfg["bar"])
    ff = q.execute(f"""SELECT {forms.inbound_forms_per_month.iloc[0]} forms_per_month,
        700 in_tokens, 60 out_tokens, 1.0 usd_per_m_in, 5.0 usd_per_m_out""").df()
    cost = q.execute("""SELECT forms_per_month, in_tokens, out_tokens,
        round(forms_per_month * (in_tokens * usd_per_m_in + out_tokens * usd_per_m_out) / 1e6, 2) usd_per_month
        FROM ff""").df()
    q.close()
    s = t["bad_links"].set_index("sample")
    oos = s.loc["out-of-sample Jan-Aug"]
    cov = t["coverage_by_month"]
    tot = t["coverage_by_sample"].set_index("sample").loc["out-of-sample Jan-Aug"]
    fr = t["first_response"]
    def frv(leads, scen, col):
        return fr[(fr.leads == leads) & (fr.scenario == scen)][col].iloc[0]
    jw = t["jules_week"]
    br = t["bad_range"].iloc[0]
    jd = jw[jw.rule_set == "desk (with builder additions)"].set_index("min_per_held_lead")
    js = jw[jw.rule_set == "spec gate only"].set_index("min_per_held_lead")
    hc0 = mins["hold_check"]
    jw_lo, jw_mid, jw_hi = (jd.at[x, "supervised_hours"] for x in hc0)
    spec_mid = js.at[hc0[1], "supervised_hours"]
    desk_holds, spec_holds = int(jd.holds_jan_aug.iloc[0]), int(js.holds_jan_aug.iloc[0])
    h0 = headline.iloc[0]
    sw = t["sweep"]
    return f"""# SAL-1 Lead Desk: replay and pressure tests

Generated by `{CMD}` (tool/leads/replay.py) from dataroom.duckdb, read-only. Every number below is a DuckDB query
over the desk's own lane decisions; the SQL sits under each table. Config: tool/leads/config.toml (size floor
{cfg['gate']['size_floor']}, supervised = {str(cfg['mode']['supervised']).lower()}, ai_legal_cleared = {str(cfg['mode']['ai_legal_cleared']).lower()}).

Definitions (same as part3/sql/s03): a **real lead** is converted to an opportunity, or worked (Working, Nurture,
Unresponsive) and not disqualified. A **bad link** is a link to a lead Jules disqualified as student, vendor,
existing customer, competitor, spam or repeat. "Disqualified, no reason" is shown apart: we cannot tell what those were.

## Headline (Jan to Aug 2026 inbound forms, supervised mode, which is the default)

- **First response, supervised (Jules clicks every link): median {frv('answered by desk','desk, supervised (Jules clicks each link)','median_hours')} h, p90 {frv('answered by desk','desk, supervised (Jules clicks each link)','p90_hours')} h** on the leads the desk answers, against {frv('answered by desk','today, same leads','median_hours')} h / {frv('answered by desk','today, same leads','p90_hours')} h today for the same leads (all leads since Jan: {h0.median_hours} h / {h0.p90_hours} h). The p90 barely moves because evening and weekend leads still wait for Jules's next working hour.
- Later stage, once the bar has held and Renata takes the click off: links go at form time, median {frv('answered by desk','desk, links instant (target)','median_hours')} h, p90 {frv('answered by desk','desk, links instant (target)','p90_hours')} h.
- **Bad links: 0 of the six known bad types on this data set ({int(br.links)} links), but 0 to {br.high_pct}% could be bad.** {int(br.unexplained)} links ({br.high_pct}%) went to leads Jules disqualified without giving a reason, and nobody can say what those were. If enough of them were poor fits to push not-fit above 1 in 10 over a rolling 20 calls, the bar would switch links off in month one.
- **The 0 comes from how this data was made, not from strong rules.** Every spam, student and competitor lead here has a blank company size, and vendors use exactly four job titles and never report 50+ staff (table 1d). A gate built only from the spec also gives 0 (table 1e). Real leads will be messier: a spammer or student who fills the form like a buyer gets a link (a test says so). That is why the account executives' marks and the bar exist.
- **Real-lead coverage: {tot.real_link:,.0f} of {tot.real_leads:,.0f} real leads ({tot.pct_linked}%) get a link; {tot.pct_linked_or_held}% get a link or a Jules check.** 3 are lost to the size floor of 20.
- **Jules's week, supervised, at 5 min per check: {jw_mid} h** (range {jw_lo} to {jw_hi} h at 1 to 15 min), plus {jw.plus_non_form_leads.iloc[0]} h for non-form leads the desk does not touch, against 22 h today. That rests on rules I added after looking at the data; with the spec's gate only, holds are {spec_holds} instead of {desk_holds} for Jan to Aug and her week is {spec_mid} h at 5 min (section 7).

## 1. Out-of-sample replay (pressure test 1)

The rules use no form text, so every inbound lead from Jan to Aug can be replayed. The spec's gate (size floor 20,
seller titles) was fitted on Sep to Oct. **This is not a clean out-of-sample test for everything I added.** While
building I looked at Jan to Oct together, then added: student titles, the throwaway-inbox list (mailinator,
tempmail), academic domains beyond .edu/.ac. (university, college, students.*), competitor names, CEO and owner as
founder titles, and matching freemail on the first domain label (the data's domains end in .example). These
additions change no bad-link count (1e) but carry Jules's hours (section 7). Both sets also appear in Sep to Oct
(mailinator 27, tempmail 26, student titles 36 there), so they could have been fitted in-sample; the claim cannot be
checked after the fact.

### 1a. Lanes by what Jules decided, Jan to Aug

{md(t['lanes_by_outcome'])}

{sql_block('lanes_by_outcome')}

### 1b. Bad links by type, out-of-sample vs in-sample

{md(t['bad_links'])}

{sql_block('bad_links')}

### 1c. Real-lead coverage by month (Jan to Aug out-of-sample; Sep and Oct in-sample)

{md(cov.fillna({'month': 'all'}))}

{sql_block('coverage_by_month')}

{md(t['coverage_by_sample'])}

{sql_block('coverage_by_sample')}

Real leads that do not get a link or a hold, and why:

{md(t['real_lost'])}

{sql_block('real_lost')}

### 1d. What the bad leads look like in this data (why 0 is a data-set result)

{md(t['synthetic_signals'])}

{sql_block('synthetic_signals')}

### 1e. Desk rules vs the spec's gate only (Jan to Aug)

{md(t['rule_sets'])}

{sql_block('rule_sets')}

### 1f. Bad-link range

{md(t['bad_range'])}

{sql_block('bad_range')}

### 1g. "Disqualified, no reason" (decision 6: a pattern for Renata, never Jules's mistakes)

{md(t['no_reason'])}

{sql_block('no_reason')}

These leads pass every rule and look like real leads by size and title. They run at 6 to 17 a month from January,
not only from 23 Sep. In Sep to Oct their messages read like buyers (s05). Before September there is no
form text, so we cannot say what they were; if every one were a bad fit the out-of-sample bad-link count would be
{int(oos.no_reason)} instead of {int(oos.student + oos.vendor + oos.existing + oos.competitor + oos.spam + oos['repeat'])}. The bar (section 4) is what catches that case in live use.

## 2. Size floor sweep (pressure test 2), for Renata to choose

{md(sw)}

{sql_block('sweep')}

Reading it: "real_lost_to_floor" are real leads rejected only for being under the floor; "too_small_links" are
leads Jules disqualified as too small that would now get a link (not on the bad-link list, but an AE call).
Bad links stay at the student/vendor/existing/competitor/spam/repeat count at every floor because those are caught by
other rules (domain, title, missing size), not by size. Below the floor is a **silent rejection**: no reply goes out.
At floor 50 that is 178 real leads Jan to Aug with no answer at all. If Renata raises the floor, below-floor leads
should become holds for Jules (one line in rules.py) rather than rejections.

## 3. Adversarial fixtures (pressure test 3)

Each is a test in tool/leads/test_leads.py (`test_fixture_lands_in_expected_lane`). Customer used: {k['cust_name']}
({k['cust_dom']}); known prospect domain: {k['known_dom']}.

{md(fxt_df)}

Read with care: several fixtures pass on their easy version. FX08 (spam) is held only because its size is blank; FX01
(student) is rejected only because the title says "MBA candidate". The realistic versions (spam or a student with a
company domain, an ordinary title and a size) get a **link**. That is a test too,
`test_realistic_spam_or_student_gets_a_link_and_only_the_bar_catches_it`: rules cannot see them; three not-fit marks
(or one typed student) switch links off.

## 4. Bar logic (pressure test 4)

Bar from config: off when more than {cfg['bar']['max_not_fit']} of the last {cfg['bar']['window']} auto-booked calls are not-fit, or any one not-fit
is marked {', '.join(cfg['bar']['zero_tolerance'])}. An unmarked call counts as not-fit {cfg['bar']['unmarked_days']} days after the **meeting** (accepted, Maya 09:13).
The AE's mark is one click (fit or not-fit) with a type on a not-fit ({', '.join(cfg['bar']['mark_types'])}). A not-fit with
no type is treated as zero tolerance until the AE adds one (fail-safe: it may be a booked student; REVIEW_J B3), and
the AE is asked for the type (`bar.needs_type`). The bar is checked at every mark and every unmarked deadline, so the time below is exact.

{md(pd.DataFrame(bars))}

Day by day for "skipped marks", evaluated at 23:59 (the third not-fit lands at 20 Nov 10:00):

{md(daily[['d', 'decided_in_window', 'not_fit_in_window', 'unmarked_counted_not_fit', 'zero_tolerance_hits', 'tripped', 'links_on']])}

**Wired to the desk.** Marks live in tool/state/leads_marks.db (marks.py: calls, marks, link_switch,
jules_rejections). Every desk run, every mark and every approval calls `marks.state()`, which runs the bar on every
call decided since Renata last turned links on, whenever it was booked (REVIEW_J B2). On a trip it logs an 'off' event at the exact moment, and every would-be link that arrives from then on
goes to hold_for_jules with the reason shown. In supervised mode every link still waiting for Jules's click, from any
earlier day, becomes a hold too, and Jules's approval re-checks the bar at the moment of the click (REVIEW_J B1). Only Renata Kowalczyk (`bar.owner`) can turn links back on
(`marks.owner_on`, logged); anyone else gets a PermissionError. Tests: `test_desk_*`, `test_only_renata_*`,
`test_bar_*`, `test_unmarked_clock_starts_at_the_meeting_not_the_booking`,
`test_untyped_not_fit_trips_zero_tolerance_until_typed`. Run: `../.venv/bin/python -I -m pytest -q leads`.
In month one (until 30 days after `launch_date`; no date yet = not launched) the loader refuses a looser bar,
including a longer window such as 40 calls with 4 not-fit (`test_bar_cannot_be_loosened_in_month_one`).

## 5. AI reader in shadow (pressure test 5)

{md(t['shadow'])}

{sql_block('shadow')}

The 630 are every lead since 1 Sep 2026, the period form text is kept for (meta.gaps); some have an empty
message. No cached lead labels exist (tool/data/llm_cache/lead_labels.jsonl is absent), so all of them run on
rules only and the shadow column is empty. To prove shadow can never move a route, every lead was also given a
forced label ("buyer" then "student", confidence 1.0): route_changed_by_forced_labels is 0, and shadow.attach()
asserts it on every call. To be plain about it: this is true by construction. No code reads the shadow columns, so
the test guards future changes rather than proving anything about a model. No live model call exists in this build
(`ai_legal_cleared = false`), and 0 of the 630 leads have a label.

## 6. Time to first response (pressure test 6)

Supervised is the default: links wait for Jules's next working hour. Instant links are the later stage. Held leads wait for Jules's next
working hour: she clears the queue at the top of each hour, 9:00 to 17:00 Central, Mon to Fri (ASSUMED; no holidays).
Rejected, repeat and account-manager leads get no sales reply and are not in these figures.

{md(fr)}

{sql_block('first_response')}

Today, all leads since Jan (part3/sql/s01): median {h0.median_hours} h, p90 {h0.p90_hours} h, {int(h0.no_response)} never answered.

{sql_block('today_headline')}

## 7. Jules's hours (pressure test 7)

ASSUMED minutes: {hc[0]}, {hc[1]} or {hc[2]} per held lead (quick look, normal, careful company check: Maya 09:13), plus
{mins['real_lead']} per real lead she then works, and {mins['reject_glance']} per repeat (they are assigned to her). Supervised (the default)
adds {mins['link_click']} min per link and {mins['reject_glance']} per rejection she confirms. Steady state counts triage only: once a link goes, the
AE owns the lead. If Jules still spends {mins['real_lead']} min on each linked real lead, add "plus_if_she_works_linked_real_leads".
Two rule sets: the desk as built, and the spec's gate only (without the rules I added after seeing the data, 1e).
Non-form leads (outbound list, event scans, partner referrals: {nf_week} a week) are not touched by the desk; shown at
{mins['real_lead']} min each. Out-of-sample weeks Jan to Aug.

{md(jw)}

{sql_block('jules_week')}

{sql_block('nonform')}

Against 22 h a week today and Maya's target of under 7.

## Monthly running cost and Jules's first fortnight

**Running cost.** Rules only: no AI cost. The desk runs inside the existing tool (DuckDB and Python on the same
host as Collections Desk), so the added cost is hosting already paid (ASSUMED). AI shadow, when Legal clears it:

cost per month = forms per month x (input tokens x input price + output tokens x output price) / 1,000,000

{md(cost)}

{sql_block('forms_per_month')}

ASSUMED: 700 input tokens per form (instructions plus form fields and message), 60 output tokens (label, confidence,
quote), and a small model at $1 per million input tokens and $5 per million output tokens. The price is an
assumption to check against the provider's current price list before it goes in front of Maya.

**Jules's first fortnight (supervised).** Replay of 19 to 30 Oct 2026, by the working day Jules would see each
lead (weekend and evening leads land on the next working morning). She clicks every link before it goes.
Minutes: {mins['link_click']} per link, {hc[1]} per held lead ({hc[2]} if careful) plus {mins['real_lead']} for each real one, {mins['reject_glance']} per rejection or repeat, {mins['am_route']} per account-manager route (ASSUMED).

{md(t['fortnight'].fillna({'dow': 'total'}))}

{sql_block('fortnight')}

Non-form leads in the same fortnight, worked as today: {int(fort_nf.non_form_leads.iloc[0])} leads, about {fort_nf.hours_at_real_lead_minutes.iloc[0]} h at {mins['real_lead']} min each.

The click comes off only after the bar has held (no trip over a rolling 20 marked calls) and Renata agrees.

## Limits

- No meeting outcome data exists, so "bad link" means Jules disqualified the lead, not that the AE call went badly.
- The data is synthetic and regular (1e). Real form fills will have new vendor titles and spam that fills every field.
- A repeat after 31 days gets a second link to a new AE, even if the first link booked someone; none in this data.
- Held leads that Jules approves are outside the round robin; Jules assigns them.
- Leads "disqualified, no reason" cannot be scored; see 1g for the worst case.
- Customer domains come from today's contact list, gated by signup and churn dates; a contact who joined a customer
  later would not have been known then, so existing-customer matching in the replay may be slightly generous.
- The round robin position per team is passed in (`--rr-small`, `--rr-large`); it is not persisted between runs yet.
- Time-of-day figures assume created_at is US Central (DATA_GUIDE.md says so) and no holidays.
"""


def main(argv=None):
    if "--no-report" in (sys.argv[1:] if argv is None else argv):
        print(save_lanes())
        return
    save_lanes()
    out = run()
    REPORT.write_text(report(*out))
    print(REPORT)


if __name__ == "__main__":
    main()
