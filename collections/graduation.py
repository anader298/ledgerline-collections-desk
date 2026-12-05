"""Graduation to auto-send, per template (COO, 2026-12-04).

Supervised mode stays the default: every reminder waits for one click. A template graduates on evidence, not on a
date. For each template that may graduate (config graduation_templates: courtesy, day7, failed_card; day 21, day 45,
second reminders and calls never do), Dana's screen shows, from the action log and the sent log:

  weeks_in_row     completed weeks in a row, counting back from last week, in which every send of the template was
                   approved without an edit or a skip (one week with no send of the template neither counts nor
                   breaks the run; a gap of more than config graduation_max_empty_weeks (1) empty weeks in a row
                   ends it; the run restarts after a revert)
  chased           payers or disputers chased by a send of the template in those weeks or this week (0 is required)
  tone_failures    drafts of the template that failed the tone check in those weeks or this week (0 is required)
  edits_skips_this_week
                   edits or skips of the template so far this week (0 is required: a problem known on the morning
                   of the click blocks it, even though the week is not complete)

  clean_sends      clean sends of the template in those weeks, shown "n of 30" (config graduation_min_clean_sends,
                   Maya 2026-12-04: 4 straight weeks AND at least 30 clean sends)

At config graduate_after_weeks (4), with at least graduation_min_clean_sends clean sends and both counts at 0, the
status reads "eligible: approve auto-send". Dana's click
logs auto_on (item_key graduation:<template>) and run_auto_sends then queues that template's tone-passed sends for the
17:00 release, which rechecks each one like any other send. Every other template stays supervised. A reminder
above config graduation_max_send_amount ($25,000, Maya 2026-12-04) is never auto-sent: it stays on Marcus's click
whatever the template. There is no dollar threshold for earning graduation.

A wrong chase is a released send of the template to a customer who had paid (a receipt received on or before the send
day that the next morning's matcher, the ledger or Marcus ties to the invoice) or who had disputed (a dispute or
escalation ticket created before the release hour on the send day, as the next morning's ticket read sees it). Any
wrong chase on a send approved after auto_on (a click made earlier the same day does not count) reverts that
template to supervised: auto_reverted is logged by
"system (next-morning check)" and the screens show a banner.

Every count, date difference and streak here is DuckDB; Python only passes frames in.
"""
from __future__ import annotations

import datetime as dt
import sys
from pathlib import Path

import duckdb
import pandas as pd

HERE = Path(__file__).resolve().parent
if str(HERE) not in sys.path:
    sys.path.insert(0, str(HERE))

ELIGIBLE_DEFAULT = ("courtesy", "day7", "failed_card")
NEVER = (("day21", "a person reads every day 21 reminder"),
         ("day45", "Dana books a call with every day 45 reminder"),
         ("second_reminder", "sent instead of a call"),
         ("calls", "a call is never automatic"))
KEY = "graduation:"
REVERT_USER = "system (next-morning check)"
AUTO_ACTIONS = ("auto_on", "auto_off", "auto_reverted")
CLEAN = ("sent_on_click", "approved", "batch_approved")
EDIT = ("edited_and_approved",)
SKIP = ("skipped",)
SENT = ("approved", "edited_and_approved", "sent_on_click", "batch_approved", "auto_sent")
RULE_TEMPLATE = (("SEND_COURTESY", "courtesy"), ("SEND_STAGE_7", "day7"), ("SEND_STAGE_21", "day21"),
                 ("SEND_STAGE_45", "day45"), ("SEND_FAILED_CARD", "failed_card"),
                 ("SEND_SECOND_REMINDER", "second_reminder"))
TRACKER_COLS = ["template_id", "eligible_template", "weeks_in_row", "since_week", "clean_sends", "min_clean_sends",
                "chased", "chased_cases", "tone_failures", "edits_skips_this_week", "auto_on", "auto_since", "status",
                "can_approve", "holiday_weeks"]


def config(cfg: dict | None = None) -> tuple[list[str], int, int]:
    cfg = cfg or {}
    return (list(cfg.get("graduation_templates") or ELIGIBLE_DEFAULT), int(cfg.get("graduate_after_weeks", 4)),
            int(cfg.get("release_hour", 17)))


def min_clean_sends(cfg: dict | None = None) -> int:
    """Maya (2026-12-04 03:15): at least this many clean sends of the template in the run of clean weeks."""
    return int((cfg or {}).get("graduation_min_clean_sends", 30))


def max_empty_weeks(cfg: dict | None = None) -> int:
    """Empty weeks (no send of the template) the run may skip over in a row. One quiet week neither counts nor breaks
    the run; a longer gap ends it, so "4 weeks in a row" cannot span months (review G, finding 5)."""
    return int((cfg or {}).get("graduation_max_empty_weeks", 1))


def excluded_weeks(cfg: dict | None = None) -> list[dt.date]:
    """Holiday weeks (config graduation_excluded_weeks, Maya 2026-12-04: weeks starting 21 and 28 Dec 2026), as the
    Monday of each. Like an empty week they neither count toward the clean weeks nor break the run, and they do not
    use up graduation_max_empty_weeks. Their clean sends are left out of the count; an edit or a skip in them still
    breaks the run, and chases and tone failures still count (review I, M6)."""
    out = set()
    for w in (cfg or {}).get("graduation_excluded_weeks") or []:
        d = w if isinstance(w, dt.date) else dt.date.fromisoformat(str(w))
        out.add(d - dt.timedelta(days=d.weekday()))
    return sorted(out)


def _hol_sql(weeks: list[dt.date]) -> str:
    if not weeks:
        return "SELECT CAST(NULL AS DATE) AS week WHERE FALSE"
    return "SELECT * FROM (VALUES " + ", ".join(f"(DATE '{w.isoformat()}')" for w in weeks) + ") v(week)"


def eligible_templates(cfg: dict | None = None) -> list[str]:
    """Templates that may ever go automatic: config graduation_templates minus the NEVER list, whatever the config
    says (day 21, day 45, second reminders and calls are never auto-sent, in any mode)."""
    never = dict(NEVER)
    return [t for t in config(cfg)[0] if t not in never]


def max_send_amount(cfg: dict | None = None) -> float:
    """Maya (2026-12-04 03:22): a reminder above this amount always waits for Marcus's click, even on a graduated
    template (and in the global automatic mode)."""
    return float((cfg or {}).get("graduation_max_send_amount", 25000))


def _alog(alog: pd.DataFrame | None) -> pd.DataFrame:
    cols = ["ts", "invoice_id", "action", "user", "note", "item_key"]
    a = alog.copy() if alog is not None and len(alog) else pd.DataFrame({c: pd.Series(dtype=object) for c in cols})
    for c in cols:
        if c not in a.columns:
            a[c] = pd.Series([None] * len(a), dtype=object)
        a[c] = a[c].astype(object).where(a[c].notna(), None)
    return a[cols]


def _frame(df, cols: dict) -> pd.DataFrame:
    if df is None or not len(df):
        return pd.DataFrame({c: pd.Series(dtype=t) for c, t in cols.items()})
    df = df.copy()
    for c, t in cols.items():
        if c not in df.columns:
            df[c] = pd.Series([None] * len(df), dtype=object)
    return df[list(cols)]


# One row per send decision on a reminder (a click, an edit, a skip, a batch approval or an auto send), with its
# template from the rule in the item key (dec:<invoice>:<rule> or send:<invoice>:<rule>). A click is logged twice
# (queued_for_release with the approval kind as the first word of the note, then the approval itself at the
# release); DISTINCT keeps one. A send dropped at the release still counts as the approval it was.
SENDS_SQL = """
WITH rt AS (SELECT * FROM (VALUES {rule_values}) t(rule_id, template_id)),
al AS (SELECT * FROM alog WHERE CAST(ts AS DATE) <= CAST($d AS DATE)),
x AS (
  SELECT DISTINCT CAST(ts AS DATE) AS d, invoice_id, item_key,
         CASE WHEN action = 'queued_for_release' THEN split_part(note, ',', 1) ELSE action END AS kind
  FROM al
  WHERE item_key LIKE 'dec:%' OR item_key LIKE 'send:%')
SELECT x.d, date_trunc('week', x.d)::DATE AS week, x.invoice_id, x.item_key, rt.template_id, x.kind,
       list_contains($clean, x.kind) AS is_clean, list_contains($edit, x.kind) AS is_edit,
       list_contains($skip, x.kind) AS is_skip
FROM x JOIN rt ON rt.rule_id = split_part(x.item_key, ':', 3)
WHERE list_contains($clean, x.kind) OR list_contains($edit, x.kind) OR list_contains($skip, x.kind)
   OR x.kind = 'auto_sent'
"""

# Released sends (the approval action the release logs, or a direct send) that the morning of $d shows went to a payer
# or a disputer. Payer: a receipt received on or before the send day that the tool ties to the invoice by $d (applied
# in the ledger by $d and received before $d, C's auto band that morning, or Marcus's confirmed match). Disputer: a
# dispute or escalation signal at or above hold_min_confidence on the invoice, or on the customer with no invoice
# named, from a ticket created before the release hour on the send day.
WRONG_SQL = """
WITH rt AS (SELECT * FROM (VALUES {rule_values}) t(rule_id, template_id)),
p AS (SELECT CAST($d AS DATE) AS d),
al AS (SELECT * FROM alog WHERE CAST(ts AS DATE) <= (SELECT d FROM p)),
sent0 AS (
  SELECT DISTINCT CAST(a.ts AS DATE) AS s, a.invoice_id, a.item_key, rt.template_id
  FROM al a JOIN rt ON rt.rule_id = split_part(a.item_key, ':', 3)
  WHERE list_contains($sent, a.action) AND a.invoice_id IS NOT NULL
    AND (a.item_key LIKE 'dec:%' OR a.item_key LIKE 'send:%') AND CAST(a.ts AS DATE) < (SELECT d FROM p)),
-- approved_ts: when the send was approved (the click or the auto queue, logged queued_for_release), not when the
-- release logged it at 17:00; the revert check compares it with the moment auto went on
sent AS (
  SELECT s0.s, s0.invoice_id, s0.template_id, min(CAST(b.ts AS TIMESTAMP)) AS approved_ts
  FROM sent0 s0 JOIN al b ON b.item_key = s0.item_key AND CAST(b.ts AS DATE) = s0.s
   AND (list_contains($sent, b.action) OR b.action = 'queued_for_release')
  GROUP BY 1, 2, 3),
matched AS (
  SELECT y.invoice_id, y.payment_id, CAST(y.received_date AS DATE) AS r FROM pay y, p
  WHERE y.invoice_id IS NOT NULL AND CAST(y.received_date AS DATE) < p.d
    AND y.applied_date IS NOT NULL AND CAST(y.applied_date AS DATE) <= p.d
  UNION ALL
  SELECT c.invoice_id, c.payment_id, CAST(c.received_date AS DATE) FROM cands c, p
  WHERE c.band = 'auto' AND coalesce(c.is_top, TRUE) AND c.invoice_id IS NOT NULL AND CAST(c.received_date AS DATE) < p.d
  UNION ALL
  SELECT a.invoice_id, y.payment_id, CAST(y.received_date AS DATE)
  FROM al a JOIN pay y ON y.payment_id = substr(a.item_key, 6)
  WHERE a.action = 'match_confirmed' AND a.item_key LIKE 'rcpt:%' AND a.invoice_id IS NOT NULL),
payer AS (
  SELECT s.s, s.invoice_id, s.template_id, s.approved_ts, 'payer' AS chase,
         'paid by ' || string_agg(DISTINCT m.payment_id, ', ' ORDER BY m.payment_id) || ' received '
           || strftime(min(m.r), '%d %b') AS evidence
  FROM sent s JOIN matched m ON m.invoice_id = s.invoice_id AND m.r <= s.s
  GROUP BY 1, 2, 3, 4),
disp AS (
  SELECT s.s, s.invoice_id, s.template_id, s.approved_ts, 'disputer' AS chase,
         'disputed in ' || string_agg(DISTINCT g.ticket_id, ', ' ORDER BY g.ticket_id) AS evidence
  FROM sent s JOIN inv i ON i.invoice_id = s.invoice_id
  JOIN sig g ON (g.invoice_id = s.invoice_id OR (g.invoice_id IS NULL AND g.customer_id = i.customer_id))
  WHERE g.signal IN ('dispute', 'escalation') AND coalesce(g.confidence, 1) >= CAST($hold_min AS DOUBLE)
    AND CAST(g.created_at AS TIMESTAMP) < CAST(s.s AS TIMESTAMP) + to_hours(CAST($release_hour AS INTEGER))
  GROUP BY 1, 2, 3, 4)
SELECT s AS d, date_trunc('week', s)::DATE AS week, invoice_id, template_id, chase, evidence, approved_ts FROM payer
UNION ALL
SELECT s, date_trunc('week', s)::DATE, invoice_id, template_id, chase, evidence, approved_ts FROM disp
WHERE (s, invoice_id) NOT IN (SELECT (s, invoice_id) FROM payer)
ORDER BY d, invoice_id
"""

STATE_SQL = """
-- the latest auto_on / auto_off / auto_reverted per template on or before $d
SELECT substr(item_key, length($key) + 1) AS template_id, arg_max(action, ts) AS last_action,
       arg_max(CAST(ts AS DATE), ts) AS last_d, max(CAST(ts AS TIMESTAMP)) AS last_ts,
       arg_max("user", ts) AS last_user, arg_max(note, ts) AS last_note,
       max(CAST(ts AS DATE)) FILTER (WHERE action IN ('auto_off', 'auto_reverted')) AS reset_d
FROM alog WHERE item_key LIKE $key || '%' AND list_contains($auto_actions, action) AND CAST(ts AS DATE) <= CAST($d AS DATE)
GROUP BY 1
"""

TRACKER_SQL = """
WITH p AS (SELECT CAST($d AS DATE) AS d, date_trunc('week', CAST($d AS DATE))::DATE AS this_week),
t AS (SELECT * FROM (VALUES {tpl_values}) v(template_id, eligible_template, ord)),
-- holiday weeks (config graduation_excluded_weeks): neither count nor break the run, nor use up the empty-week allowance
hol AS ({hol_sql}),
-- completed weeks only, and only weeks after the week of the last revert or switch-off (the run restarts there)
w AS (
  SELECT s.template_id, s.week, count(*) FILTER (WHERE is_clean) AS n_clean,
         count(*) FILTER (WHERE is_edit) AS n_edit, count(*) FILTER (WHERE is_skip) AS n_skip
  FROM sends s LEFT JOIN st USING (template_id), p
  WHERE s.week < p.this_week AND (st.reset_d IS NULL OR s.week > date_trunc('week', st.reset_d))
  GROUP BY 1, 2
  HAVING count(*) FILTER (WHERE is_clean OR is_edit OR is_skip) > 0
     -- a holiday week is left out of the count, but an edit or a skip in it still breaks the run (review I, M6)
     AND (s.week NOT IN (SELECT week FROM hol) OR count(*) FILTER (WHERE is_edit OR is_skip) > 0)),
-- newer: the next week with sends (or this week). More than $max_empty empty weeks between a week and the next one
-- ends the run there, as an edit or a skip does
r00 AS (SELECT *, coalesce(lag(week) OVER (PARTITION BY template_id ORDER BY week DESC), (SELECT this_week FROM p)) AS newer
       FROM w),
-- the gap in weeks without the holiday weeks inside it
r0 AS (SELECT r00.*, datediff('day', r00.week, r00.newer)
                     - 7 * (SELECT count(*) FROM hol h WHERE h.week > r00.week AND h.week < r00.newer) AS gap_days
       FROM r00),
r AS (SELECT *, count(*) FILTER (WHERE n_edit + n_skip > 0
                                   OR gap_days > 7 * (CAST($max_empty AS INTEGER) + 1))
                  OVER (PARTITION BY template_id ORDER BY week DESC ROWS BETWEEN UNBOUNDED PRECEDING AND CURRENT ROW) AS bad_seen
      FROM r0),
streak AS (SELECT template_id, count(*) AS weeks_in_row, min(week) AS since_week, sum(n_clean) AS clean_sends
           FROM r WHERE bad_seen = 0 GROUP BY 1),
-- chases and tone failures count from the start of the run up to this morning, the current week included
win AS (SELECT t.template_id, coalesce(k.since_week, (SELECT this_week FROM p)) AS since_week
        FROM t LEFT JOIN streak k USING (template_id)),
ch AS (SELECT x.template_id, count(*) AS chased,
              string_agg(x.invoice_id || ' (' || x.chase || ', ' || strftime(x.d, '%d %b') || ')', '; ' ORDER BY x.d) AS chased_cases
       FROM wrong x JOIN win USING (template_id)
       WHERE x.week >= win.since_week GROUP BY 1),
tf AS (SELECT f.template_id, count(*) AS tone_failures FROM tone f JOIN win USING (template_id)
       WHERE f.week >= win.since_week GROUP BY 1),
-- the current, incomplete week: it never adds to the run, but an edit or a skip in it blocks the click
cw AS (SELECT s.template_id, count(*) FILTER (WHERE is_edit OR is_skip) AS edits_skips_this_week
       FROM sends s, p WHERE s.week = p.this_week GROUP BY 1)
SELECT t.template_id, t.eligible_template, coalesce(k.weeks_in_row, 0) AS weeks_in_row, k.since_week,
       CAST(coalesce(k.clean_sends, 0) AS BIGINT) AS clean_sends, CAST($min_sends AS BIGINT) AS min_clean_sends,
       coalesce(ch.chased, 0) AS chased, ch.chased_cases, coalesce(tf.tone_failures, 0) AS tone_failures,
       coalesce(cw.edits_skips_this_week, 0) AS edits_skips_this_week,
       coalesce(st.last_action = 'auto_on', FALSE) AS auto_on,
       CASE WHEN st.last_action = 'auto_on' THEN st.last_d END AS auto_since,
       CASE WHEN NOT t.eligible_template THEN 'never eligible'
            WHEN st.last_action = 'auto_on' THEN 'auto-send on since ' || strftime(st.last_d, '%d %b %Y')
            WHEN coalesce(k.weeks_in_row, 0) >= $need AND coalesce(k.clean_sends, 0) >= $min_sends
                 AND coalesce(ch.chased, 0) = 0 AND coalesce(tf.tone_failures, 0) = 0
                 AND coalesce(cw.edits_skips_this_week, 0) = 0
                 THEN 'eligible: approve auto-send'
            WHEN coalesce(ch.chased, 0) > 0 THEN 'supervised: a payer or disputer was chased in these weeks'
            WHEN coalesce(tf.tone_failures, 0) > 0 THEN 'supervised: a draft failed the tone check in these weeks'
            WHEN coalesce(cw.edits_skips_this_week, 0) > 0 THEN 'supervised: a send was edited or skipped this week'
            ELSE 'supervised: ' || coalesce(k.weeks_in_row, 0) || ' of ' || $need || ' weeks, '
                 || CAST(coalesce(k.clean_sends, 0) AS BIGINT) || ' of ' || $min_sends || ' clean sends' END AS status,
       t.eligible_template AND coalesce(st.last_action, '') <> 'auto_on' AND coalesce(k.weeks_in_row, 0) >= $need
         AND coalesce(k.clean_sends, 0) >= $min_sends AND coalesce(ch.chased, 0) = 0 AND coalesce(tf.tone_failures, 0) = 0
         AND coalesce(cw.edits_skips_this_week, 0) = 0 AS can_approve,
       -- holiday weeks in the run so far, or among the last weeks before it (this week included)
       (SELECT string_agg(strftime(h.week, '%d %b'), ', ' ORDER BY h.week) FROM hol h, p
        WHERE h.week <= p.this_week
          AND h.week >= least(coalesce(k.since_week, p.this_week), p.this_week)
                         - to_weeks(CAST($need AS INTEGER) + CAST($max_empty AS INTEGER) + 2)) AS holiday_weeks
FROM t LEFT JOIN streak k USING (template_id) LEFT JOIN ch USING (template_id) LEFT JOIN tf USING (template_id)
LEFT JOIN cw USING (template_id) LEFT JOIN st USING (template_id)
ORDER BY t.ord
"""

TONE_SQL = """
SELECT CAST(ts AS DATE) AS d, date_trunc('week', CAST(ts AS DATE))::DATE AS week, invoice_id,
       split_part(item_key, ':', 3) AS template_id
FROM alog WHERE action = 'tone_failed' AND item_key LIKE 'tone:%' AND CAST(ts AS DATE) <= CAST($d AS DATE)
"""


def _rule_values() -> str:
    return ", ".join(f"('{r}', '{t}')" for r, t in RULE_TEMPLATE)


def _run(query: str, params: dict, **frames) -> pd.DataFrame:
    m = duckdb.connect()
    try:
        for k, v in frames.items():
            m.register(k, v)
        return m.execute(query, params).df()
    finally:
        m.close()


def sends(as_of, alog: pd.DataFrame | None) -> pd.DataFrame:
    """Every send decision on a reminder up to as_of, with its template, week and kind."""
    return _run(SENDS_SQL.format(rule_values=_rule_values()),
                dict(d=dt.date.fromisoformat(str(as_of)), clean=list(CLEAN), edit=list(EDIT), skip=list(SKIP)),
                alog=_alog(alog))


def tone_failures(as_of, alog: pd.DataFrame | None) -> pd.DataFrame:
    return _run(TONE_SQL, dict(d=dt.date.fromisoformat(str(as_of))), alog=_alog(alog))


def wrong_chases(as_of, con, alog: pd.DataFrame | None, cands: pd.DataFrame | None = None,
                 signals: pd.DataFrame | None = None, cfg: dict | None = None) -> pd.DataFrame:
    """Released reminders that the morning of as_of shows went to a payer or a disputer (one row per send)."""
    cfg = cfg or {}
    as_of = dt.date.fromisoformat(str(as_of))
    _, _, release_hour = config(cfg)
    pay = con.execute("""SELECT payment_id, invoice_id, received_date, applied_date FROM raw.finance_payments
                         WHERE received_date < CAST(? AS DATE)""", [as_of]).df()
    inv = con.execute("SELECT invoice_id, customer_id FROM raw.finance_invoices").df()
    c = _frame(cands, {"invoice_id": object, "payment_id": object, "band": object, "is_top": object,
                       "received_date": "datetime64[ns]"})
    g = _frame(signals, {"ticket_id": object, "customer_id": object, "invoice_id": object, "signal": object,
                         "confidence": float, "created_at": "datetime64[ns]"})
    return _run(WRONG_SQL.format(rule_values=_rule_values()),
                dict(d=as_of, sent=list(SENT), hold_min=float(cfg.get("hold_min_confidence", 0.6)),
                     release_hour=release_hour),
                alog=_alog(alog), pay=pay, inv=inv, cands=c, sig=g)


def state(as_of, alog: pd.DataFrame | None) -> pd.DataFrame:
    """Auto-send state per template: the latest auto_on, auto_off or auto_reverted on or before as_of."""
    return _run(STATE_SQL, dict(d=dt.date.fromisoformat(str(as_of)), key=KEY, auto_actions=list(AUTO_ACTIONS)),
                alog=_alog(alog))


def auto_templates(as_of, alog: pd.DataFrame | None) -> list[str]:
    st = state(as_of, alog)
    return sorted(st[st.last_action == "auto_on"].template_id.tolist()) if len(st) else []


def tracker(as_of, con, alog: pd.DataFrame | None, cands: pd.DataFrame | None = None,
            signals: pd.DataFrame | None = None, cfg: dict | None = None) -> pd.DataFrame:
    """One row per template: the graduation templates first, then the ones that never graduate."""
    eligible, need, _ = config(cfg)
    as_of = dt.date.fromisoformat(str(as_of))
    tpls = [(t, True) for t in eligible] + [(t, False) for t, _ in NEVER if t not in eligible]
    tpl_values = ", ".join(f"('{t}', {str(e).upper()}, {i})" for i, (t, e) in enumerate(tpls))
    return _run(TRACKER_SQL.format(tpl_values=tpl_values, hol_sql=_hol_sql(excluded_weeks(cfg))), dict(d=as_of, need=need, min_sends=min_clean_sends(cfg),
                                                                 max_empty=max_empty_weeks(cfg)),
                sends=sends(as_of, alog), st=state(as_of, alog), tone=tone_failures(as_of, alog),
                wrong=wrong_chases(as_of, con, alog, cands, signals, cfg))[TRACKER_COLS]


def reverts_due(as_of, con, alog: pd.DataFrame | None, cands: pd.DataFrame | None = None,
                signals: pd.DataFrame | None = None, cfg: dict | None = None) -> pd.DataFrame:
    """Templates on auto-send with a wrong chase on a send approved after auto went on: each must revert to
    supervised. One row per template, with the first such chase. A send approved before the auto_on click (a manual
    click earlier that day, released at 17:00) is not an auto send and never reverts it (review G, finding 6)."""
    st = state(as_of, alog)
    wr = wrong_chases(as_of, con, alog, cands, signals, cfg)
    return _run("""
        SELECT w.template_id, arg_min(w.invoice_id, w.d) AS invoice_id, min(w.d) AS d, arg_min(w.chase, w.d) AS chase,
               arg_min(w.evidence, w.d) AS evidence, count(*) AS n
        FROM wr w JOIN st USING (template_id)
        WHERE st.last_action = 'auto_on' AND w.d >= st.last_d AND w.approved_ts >= st.last_ts
        GROUP BY 1 ORDER BY 1""", {}, wr=wr, st=st)


def never_reason(template_id: str) -> str | None:
    return dict(NEVER).get(template_id)
