"""Workstream B: one decision per unpaid invoice per day, each tied to a policy line.

    import sys; sys.path.insert(0, "tool/collections")
    import engine
    dec = engine.decide("2026-10-31")          # DataFrame, contract columns + extras
    python tool/collections/engine.py --as-of 2026-10-31   # writes out/decisions.parquet, out/ticket_signals.parquet, docs/rules.md

Rules are data (rules.yaml); numbers are parameters (config.yaml). Every
predicate and every count is computed in DuckDB: facts are built by FACTS_SQL,
each rule's condition_sql is evaluated over them, and summaries are queries.

Inputs: core.invoice_state / core.tickets (A, read-only), matching.match_candidates
and matching.customer_blocks (C; stub if C is missing), ticket_signals (B),
and the app's action log (E, tool/state/actions.db, table action_log). Only
rows dated on or before as_of are used.

Action log vocabulary read here (E writes it):
  approved, edited_and_approved  -> a reminder was sent that day
  hold_released                  -> Finance / account manager released this invoice's hold
  dispute_fixed                  -> item_key 'dispute:<invoice>': the desk owner or Dana marked the dispute fixed on
                                    "Disputes to fix" (credit note, reissued, invoice stands). Releases the dispute
                                    hold on that invoice from that day, so reminders restart on the next run; a dispute
                                    ticket created later holds it again (REVIEW_K M1)
  call_logged                    -> the phone task was done
  review_held                    -> a person held a review item with a reason; the invoice stays held
                                    (HOLD_BY_PERSON) until a later hold_released
  ticket_read                    -> item_key 'ticket:<id>': Marcus read a vague ticket; it no longer pauses
                                    the account (HOLD_TICKET_UNREAD)
  review_dismissed               -> a person dismissed a review item with a reason; the reminder stage
                                    due that day is handled without a send (NO_ACTION_DISMISSED), or,
                                    for a call item (item_key ends :REVIEW_CALL_PAYMENT_PLAN), the call
                                    is handled until the next reminder goes out
  account_held / account_released -> item_key 'account:<customer_id>': Marcus or Dana put the whole account on
                                    hold with a reason (the one-click "payment plan"); every invoice of the
                                    customer is held (HOLD_PAYMENT_PLAN) until account_released
  plan_miss_reviewed             -> item_key 'plan:<customer_id>:<due date>': Marcus reviewed a missed instalment
                                    of an imported plan and kept the plan
  plan_ended                     -> item_key 'plan:<customer_id>': the imported plan no longer applies
  invoice_replaced               -> item_key 'replace:<old>:<new>': the old invoice was reissued as the new one.
                                    No reminder on the old one (NO_ACTION_REPLACED); its person hold and
                                    possible-payment evidence move to the new one, whose reminder clock runs from
                                    its own due date (sends on the old invoice do not count). The dispute stays on
                                    the old invoice: the corrected one is what the dispute asked for, so it starts
                                    its own reminder schedule and is not held for the old dispute, nor paused at
                                    account level by it (REVIEW_K M1, Maya 08:47)
  sent_on_click, batch_approved, auto_sent count as sends too (the UI writes them)

Morning cut-off (review F): the run for day D uses receipts received before D and tickets created before
08:00 on D (config morning_cutoff_hour), as an 08:00 run would.

Send-time recheck (release, config release_hour, default 17:00): nothing the morning queue wants to send leaves
before the release. At release, release_check() re-runs the decision with receipts received on or before D (the
day's bank and Stripe receipts are in) and tickets created before 17:00 on D, and also looks for an unapplied
receipt from the same payer for the exact amount. A pending send that is no longer a send is dropped:
"paid before send" when a receipt covers it, "held before send" for any other new hold (a dispute that came in
during the day). The queue UI logs queued_for_release on the click and the send itself only at release:
  queued_for_release             -> a person (or auto mode) approved the send; not a send yet
  dropped_at_release             -> the release found it covered; never sent
"""
from __future__ import annotations

import argparse
import datetime as dt
import json
import sqlite3
import sys
from pathlib import Path

import duckdb
import pandas as pd
import yaml

HERE = Path(__file__).resolve().parent
TOOL = HERE.parent
ROOT = TOOL.parent
sys.path.insert(0, str(HERE))
import core_views  # noqa: E402

OUT = TOOL / "build" / "out"
ACTIONS_DB = TOOL / "state" / "actions.db"
AS_OF_DEFAULT = dt.date(2026, 10, 31)
SEND_ACTIONS = ("approved", "edited_and_approved", "sent_on_click", "batch_approved", "auto_sent")
PLAN_COLS = ["customer_id", "instalment_due_date", "amount"]
CONTRACT = ["as_of", "invoice_id", "outcome", "rule_id", "stage", "reason", "policy_quote",
            "evidence_ids", "owner", "release_condition"]


# ------------------------------------------------------------------ config and rules
def load_config(path: Path = HERE / "config.yaml") -> dict:
    import yaml_cache  # noqa: PLC0415
    cfg = yaml_cache.load(path)
    sw = TOOL / cfg.get("send_switch_file", "state/send_switch.json")
    if sw.exists():
        try:
            cfg["sends_enabled"] = bool(json.loads(sw.read_text()).get("sends_enabled", cfg["sends_enabled"]))
        except Exception:
            cfg["sends_enabled"] = False  # unreadable switch: fail safe
    return cfg


def load_rules(path: Path = HERE / "rules.yaml") -> list[dict]:
    import yaml_cache  # noqa: PLC0415
    rules = yaml_cache.load(path)
    return sorted(rules, key=lambda r: r["priority"])


def policy_text(source: str, con) -> str:
    if source.endswith("MAYA_LOG.md"):
        # the case folder's full log when it sits next to the repo, else the verbatim extract kept in the repo
        full = ROOT / "MAYA_LOG.md"
        return (full if full.exists() else TOOL / "docs" / "maya_decisions.md").read_text()
    row = con.execute("SELECT text FROM raw.docs WHERE path = ?", [source]).fetchone()
    return row[0] if row else ""


# ------------------------------------------------------------------ inputs
def action_log(as_of: dt.date, path: Path | None = None) -> pd.DataFrame:
    path = path or ACTIONS_DB  # late-bound so tests can point the engine at a scratch log
    cols = ["ts", "invoice_id", "action", "user", "note", "item_key"]
    if not path.exists():
        return pd.DataFrame(columns=cols)
    # fail closed (R4 B2): a log that exists but cannot be read raises; an empty log would drop every hold and send
    c = sqlite3.connect(f"file:{path}?mode=ro", uri=True, timeout=30)
    try:
        c.execute("PRAGMA busy_timeout = 30000")
        has = c.execute("SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'action_log'").fetchone()
        if not has:
            return pd.DataFrame(columns=cols)
        df = pd.read_sql_query("SELECT ts, invoice_id, action, user, note, item_key FROM action_log", c)
    finally:
        c.close()
    df["d"] = pd.to_datetime(df.ts, errors="coerce").dt.date
    return df[df.d <= as_of][cols]


def payment_evidence(as_of, con, same_day: bool = False) -> tuple[pd.DataFrame, pd.DataFrame, str]:
    """(candidate rows, customer blocks, source). C's matcher when present, else a stub.
    Morning cut-off: only receipts received before as_of (receipts carry a date, no time).
    same_day=True (the 17:00 release): receipts received on as_of count too."""
    op = "<=" if same_day else "<"
    try:
        import matching
        cands = matching.match_candidates(as_of, con)
        m = duckdb.connect()
        m.register("c", cands)
        cands = m.execute(f"SELECT * FROM c WHERE CAST(received_date AS DATE) {op} CAST(? AS DATE)", [as_of]).df()
        m.close()
        blocks = matching.customer_blocks(as_of, con, cands)
        cands = cands[cands.band != "none"][["payment_id", "invoice_id", "band", "customer_id", "received_date"]]
        blocks = blocks[blocks.block_customer_reminders][["customer_id", "payment_ids"]]
        return cands, blocks, "matching.py"
    except Exception as e:  # stub: same customer (exact normalised name), same amount
        print(f"[engine] matching unavailable ({e}); using same-customer same-amount stub")
        cands = con.execute("""
            SELECT r.payment_id, i.invoice_id, 'suggest' AS band, i.customer_id, r.received_date
            FROM core.unapplied_receipts(CAST(? AS DATE)) r
            JOIN core.invoice_state(CAST(? AS DATE)) i
              ON i.is_unpaid_ledger AND i.amount = r.amount
             AND regexp_replace(lower(i.customer_name), '[^a-z]', '', 'g')
               = regexp_replace(lower(r.payer_name), '[^a-z]', '', 'g')
            WHERE CAST(r.received_date AS DATE) {op} CAST(? AS DATE)""".replace("{op}", op), [as_of, as_of, as_of]).df()
        blocks = con.execute("SELECT customer_id, string_agg(DISTINCT payment_id, ',') AS payment_ids FROM cands GROUP BY 1").df() \
            if len(cands) else pd.DataFrame(columns=["customer_id", "payment_ids"])
        return cands, blocks, "stub"


# ------------------------------------------------------------------ facts
FACTS_SQL = """
WITH p AS (SELECT CAST($as_of AS DATE) AS d,
                  CAST($as_of AS DATE) + to_hours(CAST($cutoff_hour AS INTEGER)) AS cutoff),
inv AS (SELECT * REPLACE (CAST(due_date AS DATE) AS due_date, CAST(issue_date AS DATE) AS issue_date,
                          CAST(card_retry_until AS DATE) AS card_retry_until)
        FROM inv_raw WHERE is_unpaid_ledger),
-- look-ahead guards: a caller may pass a log or signals built later; nothing dated after as_of is used
al AS (SELECT alog.* FROM alog, p WHERE CAST(alog.ts AS DATE) <= p.d),
-- reissued invoices (Marcus: "replaced by INV-x"); the latest replacement of an invoice wins
repl AS (
  SELECT invoice_id AS old_id, split_part(item_key, ':', 3) AS new_id, CAST(ts AS DATE) AS replaced_on,
         coalesce("user", '') AS replaced_by_user
  FROM al WHERE action = 'invoice_replaced' AND item_key LIKE 'replace:%' AND invoice_id IS NOT NULL
  QUALIFY row_number() OVER (PARTITION BY invoice_id ORDER BY ts DESC) = 1),
-- holds and releases of a replaced invoice also apply to its replacement (the hold moves with the bill)
alm AS (
  SELECT ts, invoice_id, action, "user", note, item_key FROM al
  UNION ALL
  SELECT al.ts, r.new_id, al.action, al."user", al.note, al.item_key
  FROM al JOIN repl r ON al.invoice_id = r.old_id
  WHERE al.action IN ('review_held', 'hold_released')),
rel AS (SELECT invoice_id, max(CAST(ts AS DATE)) AS released_on, max(CAST(ts AS TIMESTAMP)) AS released_ts
         FROM alm WHERE action = 'hold_released' GROUP BY 1),
-- a dispute marked fixed on "Disputes to fix" releases that invoice's dispute hold like hold_released (REVIEW_K M1)
drel AS (SELECT invoice_id, max(released_on) AS released_on, max(released_ts) AS released_ts FROM (
           SELECT invoice_id, released_on, released_ts FROM rel
           UNION ALL SELECT invoice_id, CAST(ts AS DATE), CAST(ts AS TIMESTAMP) FROM al
           WHERE action = 'dispute_fixed' AND invoice_id IS NOT NULL)
         GROUP BY 1),
sends AS (SELECT invoice_id, max(CAST(ts AS DATE)) AS last_send_date, count(*) AS n_sends,
                 bool_or(coalesce(item_key, '') LIKE '%:SEND_SECOND_REMINDER') AS second_sent
          FROM al WHERE list_contains($send_actions, action) GROUP BY 1),
calls AS (SELECT invoice_id, max(CAST(ts AS DATE)) AS last_call_date FROM al WHERE action = 'call_logged' GROUP BY 1),
-- vague tickets Marcus has marked read (COO, 2026-12-04: the account stays paused until someone has read them)
reads AS (SELECT DISTINCT substr(item_key, 8) AS ticket_id FROM al WHERE action = 'ticket_read' AND item_key LIKE 'ticket:%'),
-- review items a person held or dismissed with a reason (review B open item). Timestamps, not dates,
-- so a hold and a release on the same morning resolve in the order they were clicked.
phold AS (
  SELECT h.invoice_id, CAST(h.held_ts AS DATE) AS held_on, h.held_by, h.held_note
  FROM (SELECT invoice_id, max(ts) AS held_ts, arg_max(coalesce("user", ''), ts) AS held_by,
               arg_max(coalesce(note, ''), ts) AS held_note
        FROM alm WHERE action = 'review_held' GROUP BY 1) h
  LEFT JOIN (SELECT invoice_id, max(ts) AS rel_ts FROM alm WHERE action = 'hold_released' GROUP BY 1) r USING (invoice_id)
  WHERE r.rel_ts IS NULL OR r.rel_ts < h.held_ts),
dism AS (
  SELECT invoice_id,
    max(CAST(ts AS DATE)) FILTER (WHERE coalesce(item_key, '') NOT LIKE '%:REVIEW_CALL_%') AS stage_dismissed_on,
    max(CAST(ts AS DATE)) FILTER (WHERE coalesce(item_key, '') LIKE '%:REVIEW_CALL_%') AS call_dismissed_on,
    arg_max(coalesce("user", ''), ts) AS dismissed_by, arg_max(coalesce(note, ''), ts) AS dismissed_note
  FROM al WHERE action = 'review_dismissed' GROUP BY 1),
-- morning cut-off: a ticket counts from the run after it was created (before 08:00 on the run day)
-- tts: a ticket created later the same day a hold was released or a dispute fixed still counts (R4 B3)
s0 AS (SELECT sig.*, CAST(sig.created_at AS DATE) AS tdate, CAST(sig.created_at AS TIMESTAMP) AS tts FROM sig, p WHERE CAST(sig.created_at AS TIMESTAMP) < p.cutoff),
-- possible-payment and escalation evidence naming a replaced invoice moves to its replacement; a dispute does not
-- (REVIEW_K M1: the corrected invoice starts its own reminder schedule)
s AS (SELECT * FROM s0
      UNION ALL BY NAME
      SELECT s0.* REPLACE (r.new_id AS invoice_id) FROM s0 JOIN repl r ON s0.invoice_id = r.old_id
      WHERE s0.signal <> 'dispute'),
-- invoice-linked disputes (the ticket names this invoice)
d_inv AS (
  SELECT i.invoice_id, min(s.tdate) AS since, min(s.tts) AS since_ts, string_agg(s.ticket_id, ',' ORDER BY s.ticket_id) AS tickets,
         arg_min(s.ticket_id || ': "' || s.evidence_quote || '"', s.tdate) AS ev
  FROM inv i JOIN s ON s.invoice_id = i.invoice_id AND s.customer_id = i.customer_id
  LEFT JOIN drel rel ON rel.invoice_id = i.invoice_id
  WHERE s.signal = 'dispute' AND s.confidence >= $hold_min
    AND (rel.released_ts IS NULL OR rel.released_ts < s.tts)
  GROUP BY 1),
-- disputes that name no invoice: the customer's invoices issued up to N days after the ticket
d_cust AS (
  SELECT i.invoice_id, min(s.tdate) AS since, min(s.tts) AS since_ts, string_agg(s.ticket_id, ',' ORDER BY s.ticket_id) AS tickets,
         arg_min(s.ticket_id || ': "' || s.evidence_quote || '"', s.tdate) AS ev
  FROM inv i JOIN s ON s.customer_id = i.customer_id AND s.invoice_id IS NULL
  LEFT JOIN drel rel ON rel.invoice_id = i.invoice_id
  WHERE s.signal = 'dispute' AND s.confidence >= $hold_min
    AND i.issue_date <= s.tdate + CAST($unlinked_window AS INTEGER)
    AND (rel.released_ts IS NULL OR rel.released_ts < s.tts)
  GROUP BY 1),
esc AS (
  SELECT i.invoice_id, min(s.tdate) AS since, string_agg(s.ticket_id, ',' ORDER BY s.ticket_id) AS tickets,
         arg_min(s.ticket_id || ': "' || s.evidence_quote || '"', s.tdate) AS ev
  FROM inv i JOIN s ON s.customer_id = i.customer_id
  LEFT JOIN rel ON rel.invoice_id = i.invoice_id
  WHERE s.signal = 'escalation' AND s.confidence >= $hold_min
    AND (rel.released_ts IS NULL OR rel.released_ts < s.tts)
  GROUP BY 1),
claim AS (
  SELECT i.invoice_id, min(s.tdate) AS since, string_agg(s.ticket_id, ',' ORDER BY s.ticket_id) AS tickets,
         arg_min(s.ticket_id || ': "' || s.evidence_quote || '"', s.tdate) AS ev
  FROM inv i JOIN s ON s.customer_id = i.customer_id, p
  LEFT JOIN rel ON rel.invoice_id = i.invoice_id
  WHERE s.signal = 'payment_claim' AND s.confidence >= $hold_min
    AND s.tdate >= p.d - CAST($claim_lookback AS INTEGER)
    AND (rel.released_ts IS NULL OR rel.released_ts < s.tts)
  GROUP BY 1),
-- vague tickets (soft signal between review_min and hold_min) not yet marked read: the whole account pauses.
-- No expiry while unread (COO, 2026-12-04: "until someone has read them"); since = the oldest unread ticket's
-- date, so after hold_escalate_after_days (14) the hold goes to Dana like every other hold.
unclear AS (
  SELECT i.invoice_id, string_agg(s.ticket_id, ',' ORDER BY s.ticket_id) AS tickets, min(s.tdate) AS since,
         arg_max(s.ticket_id || ': "' || s.evidence_quote || '"', s.tdate) AS ev
  FROM inv i JOIN s ON s.customer_id = i.customer_id
  WHERE s.signal IN ('dispute', 'escalation', 'payment_claim')
    AND s.confidence >= $review_min AND s.confidence < $hold_min
    AND s.ticket_id NOT IN (SELECT ticket_id FROM reads)
  GROUP BY 1),
-- rules-only fallback (review B): a ticket the rules cannot classify but that talks about our charges or privacy
-- is the vague ticket of the rules-only mode: it pauses the account until read, with no expiry (same as unclear)
unclass AS (
  SELECT i.invoice_id, string_agg(s.ticket_id, ',' ORDER BY s.ticket_id) AS tickets, min(s.tdate) AS since,
         arg_max(s.ticket_id || ': "' || s.evidence_quote || '"', s.tdate) AS ev
  FROM inv i JOIN s ON s.customer_id = i.customer_id
  WHERE s.signal = 'unclassified' AND CAST($unclass_on AS BOOLEAN)
    AND s.ticket_id NOT IN (SELECT ticket_id FROM reads)
  GROUP BY 1),
-- account-level dispute (COO, 2026-12-04): while any invoice of the customer is on a dispute hold, every other
-- unpaid invoice of that customer is paused too. Ends when that dispute is released or paid.
acct_disp AS (
  SELECT i.customer_id, min(x.since) AS since, min(x.since_ts) AS since_ts,
         string_agg(DISTINCT x.invoice_id, ',' ORDER BY x.invoice_id) AS dispute_invoices,
         string_agg(DISTINCT x.tickets, ',') AS dispute_tickets, arg_min(x.ev, x.since) AS ev
  FROM (SELECT invoice_id, since, since_ts, tickets, ev FROM d_inv UNION ALL SELECT invoice_id, since, since_ts, tickets, ev FROM d_cust) x
  JOIN inv i USING (invoice_id)
  WHERE x.invoice_id NOT IN (SELECT old_id FROM repl)   -- a reissued invoice's dispute does not pause the account
  GROUP BY 1),
open_esc AS (
  SELECT i.invoice_id, string_agg(t.ticket_id, ',' ORDER BY t.ticket_id) AS tickets,
         arg_max(t.ticket_id || ': "' || t.subject || '"', t.created_at) AS ev
  FROM inv i JOIN tix t ON t.customer_id = i.customer_id, p
  WHERE CAST(t.created_at AS TIMESTAMP) < p.cutoff
    AND (t.resolved_at_asof IS NULL OR CAST(t.resolved_at_asof AS TIMESTAMP) >= p.cutoff)
    AND list_contains($open_prios, t.priority)
  GROUP BY 1),
pay AS (
  SELECT i.invoice_id, min(x.received_date) AS since,
         string_agg(DISTINCT x.payment_id, ',') AS payments
  FROM inv i JOIN (
      SELECT invoice_id, NULL AS customer_id, payment_id, received_date FROM cands
      UNION ALL
      SELECT r.new_id, NULL, c.payment_id, c.received_date FROM cands c JOIN repl r ON c.invoice_id = r.old_id
      UNION ALL
      SELECT NULL, b.customer_id, b.payment_ids, NULL FROM blocks b) x
    ON x.invoice_id = i.invoice_id OR x.customer_id = i.customer_id
  GROUP BY 1),
-- account on hold with a reason, e.g. "payment plan" (COO, 2026-12-04): every invoice of the customer
acct_hold AS (
  SELECT h.customer_id, CAST(h.held_ts AS DATE) AS held_on, h.held_by, h.held_note
  FROM (SELECT split_part(item_key, ':', 2) AS customer_id, max(ts) AS held_ts,
               arg_max(coalesce("user", ''), ts) AS held_by, arg_max(coalesce(note, ''), ts) AS held_note
        FROM al WHERE action = 'account_held' AND item_key LIKE 'account:%' GROUP BY 1) h
  LEFT JOIN (SELECT split_part(item_key, ':', 2) AS customer_id, max(ts) AS rel_ts
             FROM al WHERE action = 'account_released' AND item_key LIKE 'account:%' GROUP BY 1) r USING (customer_id)
  WHERE r.rel_ts IS NULL OR r.rel_ts < h.held_ts),
-- imported payment plans (plans.py): instalments matched against the customer's payments
plan_sched AS (
  SELECT customer_id, CAST(instalment_due_date AS DATE) AS due, CAST(amount AS DOUBLE) AS amount,
         sum(CAST(amount AS DOUBLE)) OVER (PARTITION BY customer_id ORDER BY CAST(instalment_due_date AS DATE)
                                           ROWS UNBOUNDED PRECEDING) AS cum_due,
         min(CAST(instalment_due_date AS DATE)) OVER (PARTITION BY customer_id) - CAST($plan_lookback AS INTEGER) AS plan_start,
         max(CAST(instalment_due_date AS DATE)) OVER (PARTITION BY customer_id) AS last_due,
         min(TRY_CAST(agreed_on AS DATE)) OVER (PARTITION BY customer_id) AS agreed_on
  FROM plans),
plan_inst AS (
  SELECT ps.customer_id, ps.due, ps.amount, ps.cum_due, ps.plan_start, ps.last_due, ps.agreed_on,
         coalesce(sum(y.amount), 0) AS paid_by_grace
  FROM plan_sched ps CROSS JOIN p
  LEFT JOIN ppay y ON y.customer_id = ps.customer_id AND y.received_date >= ps.plan_start
       AND y.received_date <= ps.due + CAST($plan_grace AS INTEGER)
       AND (y.received_date < p.d OR (CAST($same_day AS BOOLEAN) AND y.received_date = p.d))
  GROUP BY ps.customer_id, ps.due, ps.amount, ps.cum_due, ps.plan_start, ps.last_due, ps.agreed_on),
plan_flags AS (
  SELECT pi.*,
    p.d > pi.due + CAST($plan_grace AS INTEGER) AND pi.paid_by_grace < pi.cum_due - 0.005 AS missed,
    'plan:' || pi.customer_id || ':' || strftime(pi.due, '%Y-%m-%d')
      IN (SELECT item_key FROM al WHERE action = 'plan_miss_reviewed') AS reviewed
  FROM plan_inst pi, p),
plan_end AS (SELECT split_part(item_key, ':', 2) AS customer_id, min(CAST(ts AS DATE)) AS ended_on
             FROM al WHERE action = 'plan_ended' AND item_key LIKE 'plan:%' GROUP BY 1),
plan_state AS (
  SELECT f.customer_id, min(f.plan_start) AS plan_start, max(f.last_due) AS last_due, count(*) AS n_instalments,
         min(f.due) FILTER (WHERE f.missed AND NOT f.reviewed) AS missed_due,
         arg_min(f.amount, f.due) FILTER (WHERE f.missed AND NOT f.reviewed) AS missed_amount,
         count(*) FILTER (WHERE f.missed) AS n_missed,
         -- policy: the VP Finance approves plans up to plan_vp_max_days (90); longer is flagged until plan_approved
         datediff('day', least(min(f.due), coalesce(min(f.agreed_on), min(f.due))), max(f.due)) AS length_days,
         datediff('day', least(min(f.due), coalesce(min(f.agreed_on), min(f.due))), max(f.due)) > CAST($plan_vp_max AS INTEGER)
           AND 'planapproval:' || f.customer_id NOT IN (SELECT item_key FROM al WHERE action = 'plan_approved'
                                                         AND item_key IS NOT NULL) AS needs_vp_approval
  FROM plan_flags f LEFT JOIN plan_end e USING (customer_id), p
  WHERE e.ended_on IS NULL
  GROUP BY 1
  HAVING min(p.d) >= min(f.plan_start)
     AND (min(p.d) <= max(f.last_due) + CAST($plan_grace AS INTEGER)
          OR min(f.due) FILTER (WHERE f.missed AND NOT f.reviewed) IS NOT NULL)),
base AS (
  SELECT i.*, p.d AS run_date,
    i.payment_method = 'card' AND p.d <= i.card_retry_until AS in_card_retry,
    -- stage of reminder due today (or earlier, if a day was missed)
    CASE
      WHEN i.payment_method = 'card' THEN CASE WHEN p.d > i.card_retry_until THEN 'failed_card' END
      WHEN i.days_past_due >= 45 THEN 'd45'
      WHEN i.days_past_due >= 21 THEN 'd21'
      WHEN i.days_past_due >= 7 THEN 'd7'
      WHEN i.days_past_due BETWEEN -CAST($courtesy AS INTEGER) AND -1 THEN 'courtesy'
    END AS stage,
    sends.last_send_date, coalesce(sends.n_sends, 0) AS n_sends, coalesce(sends.second_sent, FALSE) AS second_sent,
    calls.last_call_date,
    phold.invoice_id IS NOT NULL AS person_hold, phold.held_on, phold.held_by, phold.held_note,
    dism.stage_dismissed_on, dism.call_dismissed_on, dism.dismissed_by, dism.dismissed_note
  FROM inv i, p
  LEFT JOIN sends ON sends.invoice_id = i.invoice_id
  LEFT JOIN calls ON calls.invoice_id = i.invoice_id
  LEFT JOIN phold ON phold.invoice_id = i.invoice_id
  LEFT JOIN dism ON dism.invoice_id = i.invoice_id),
staged AS (
  SELECT *,
    CASE stage WHEN 'failed_card' THEN card_retry_until + 1
               WHEN 'd45' THEN due_date + 45 WHEN 'd21' THEN due_date + 21
               WHEN 'd7' THEN due_date + 7 WHEN 'courtesy' THEN due_date - CAST($courtesy AS INTEGER) END AS stage_due_date
  FROM base)
SELECT st.*,
  coalesce(st.last_send_date >= st.stage_due_date, FALSE) AS stage_already_sent,
  coalesce(st.stage_dismissed_on >= st.stage_due_date, FALSE) AS stage_dismissed,
  st.stage IS NOT NULL AS would_contact,
  st.stage IS NOT NULL AND NOT coalesce(st.last_send_date >= st.stage_due_date, FALSE)
    AND NOT coalesce(st.stage_dismissed_on >= st.stage_due_date, FALSE) AS would_send,
  st.last_send_date IS NOT NULL AND st.last_send_date <= st.run_date - CAST($phone_after AS INTEGER)
    AND (st.last_call_date IS NULL OR st.last_call_date < st.last_send_date)
    AND (st.call_dismissed_on IS NULL OR st.call_dismissed_on < st.last_send_date) AS call_due,
  pay.invoice_id IS NOT NULL AS pay_block, claim.invoice_id IS NOT NULL AS payment_claim,
  coalesce(pay.payments, '') || CASE WHEN claim.ev IS NOT NULL THEN ' ' || claim.ev ELSE '' END AS pay_evidence,
  least(pay.since, claim.since) AS pay_since,
  coalesce(d_inv.invoice_id, d_cust.invoice_id) IS NOT NULL AS dispute,
  coalesce(d_inv.ev, d_cust.ev) AS dispute_evidence, least(d_inv.since, d_cust.since) AS dispute_since,
  coalesce(d_inv.tickets, d_cust.tickets) AS dispute_tickets, d_inv.invoice_id IS NOT NULL AS dispute_names_invoice,
  esc.invoice_id IS NOT NULL AS escalation, esc.ev AS escalation_evidence, esc.since AS escalation_since, esc.tickets AS escalation_tickets,
  unclear.invoice_id IS NOT NULL OR unclass.invoice_id IS NOT NULL AS unclear,
  coalesce(unclear.ev, unclass.ev) AS unclear_evidence, concat_ws(',', unclear.tickets, unclass.tickets) AS unclear_tickets,
  least(unclear.since, unclass.since) AS unclear_since,
  ad.customer_id IS NOT NULL AND coalesce(d_inv.invoice_id, d_cust.invoice_id) IS NULL
    AND (rel.released_ts IS NULL OR rel.released_ts < ad.since_ts) AS account_dispute,
  ad.dispute_invoices AS account_dispute_invoices, ad.dispute_tickets AS account_dispute_tickets,
  ad.ev AS account_dispute_evidence, ad.since AS account_dispute_since,
  unclass.invoice_id IS NOT NULL AND unclear.invoice_id IS NULL AS unclear_rules_fallback_only,
  open_esc.invoice_id IS NOT NULL AS open_escalation, open_esc.ev AS open_escalation_evidence, open_esc.tickets AS open_escalation_tickets,
  claim.tickets AS claim_tickets,
  CAST($sends_enabled AS BOOLEAN) AS sends_enabled,
  repl.new_id AS replaced_by, repl.replaced_on, repl.replaced_by_user,
  rnew.old_id AS replaces, rnew.replaced_on AS replaces_since,
  ah.customer_id IS NOT NULL OR (ps.customer_id IS NOT NULL AND ps.missed_due IS NULL) AS plan_hold,
  ps.customer_id IS NOT NULL AND ps.missed_due IS NOT NULL AS plan_missed,
  least(ah.held_on, ps.plan_start) AS plan_since,
  coalesce(nullif(ah.held_by, ''), $ar_owner) AS plan_owner,
  CASE WHEN ah.customer_id IS NOT NULL THEN 'account held by ' || coalesce(nullif(ah.held_by, ''), 'someone')
            || ' on ' || strftime(ah.held_on, '%Y-%m-%d') || ': ' || coalesce(nullif(ah.held_note, ''), 'no reason given')
       ELSE 'imported plan, ' || ps.n_instalments || ' instalments, every one so far on time' END
    || CASE WHEN ps.needs_vp_approval THEN '; over ' || CAST($plan_vp_max AS INTEGER) || ' days: needs CFO approval, currently the CEO (' || ps.length_days || ' days, over '
                 || CAST($plan_vp_max AS INTEGER) || ')' ELSE '' END AS plan_note,
  coalesce(ps.needs_vp_approval, FALSE) AS plan_needs_vp_approval, ps.length_days AS plan_length_days,
  ps.missed_due AS plan_missed_due, format('{:,.0f}', ps.missed_amount) AS plan_missed_amount,
  CASE WHEN ps.missed_due IS NOT NULL THEN 'plan:' || st.customer_id || ':' || strftime(ps.missed_due, '%Y-%m-%d') END AS plan_item_key
FROM staged st
LEFT JOIN pay ON pay.invoice_id = st.invoice_id
LEFT JOIN claim ON claim.invoice_id = st.invoice_id
LEFT JOIN d_inv ON d_inv.invoice_id = st.invoice_id
LEFT JOIN d_cust ON d_cust.invoice_id = st.invoice_id
LEFT JOIN esc ON esc.invoice_id = st.invoice_id
LEFT JOIN unclear ON unclear.invoice_id = st.invoice_id
LEFT JOIN unclass ON unclass.invoice_id = st.invoice_id
LEFT JOIN open_esc ON open_esc.invoice_id = st.invoice_id
LEFT JOIN acct_disp ad ON ad.customer_id = st.customer_id
LEFT JOIN rel ON rel.invoice_id = st.invoice_id
LEFT JOIN repl ON repl.old_id = st.invoice_id
LEFT JOIN repl rnew ON rnew.new_id = st.invoice_id
LEFT JOIN acct_hold ah ON ah.customer_id = st.customer_id
LEFT JOIN plan_state ps ON ps.customer_id = st.customer_id
"""

# Customer-level facts over the per-invoice facts (COO call routing, 2026-12-04): a call under the email threshold
# becomes one second reminder email, never for a held, disputed, top-50 or account-paused customer.
ROUTING_SQL = """
SELECT f0.*, f0.customer_held_any AS customer_held,
  f0.call_due AND f0.amount < CAST($email_below AS DOUBLE) AND NOT coalesce(f0.is_top50, FALSE)
    AND NOT f0.customer_held_any AND NOT f0.second_sent AND f0.replaced_by IS NULL AS second_email_due
FROM (SELECT f.*, bool_or(f.pay_block OR f.payment_claim OR f.dispute OR f.account_dispute OR f.escalation
                          OR f.open_escalation OR f.unclear OR f.person_hold OR f.plan_hold OR f.plan_missed
                          OR f.in_card_retry) OVER (PARTITION BY f.customer_id) AS customer_held_any
      FROM f_raw f) f0
"""


def load_plans(path: Path | None = None, cfg: dict | None = None) -> pd.DataFrame:
    """Imported payment plans (plans.py writes the file). Missing file = no plans. Fixtures are never read here."""
    import plans as plans_mod  # noqa: PLC0415
    cfg = cfg or {}
    path = path or (TOOL / cfg.get("payment_plans_file", "state/payment_plans.csv"))
    return plans_mod.load(path)


def plan_payments(as_of, con, cands, plans: pd.DataFrame) -> pd.DataFrame:
    """Payments that can pay a plan instalment: receipts applied to the customer's invoices by as_of, plus
    unapplied receipts C's matcher points at the customer. Only built when a plan exists (keeps the replay fast)."""
    cols = {"payment_id": pd.Series(dtype=str), "received_date": pd.Series(dtype="datetime64[ns]"),
            "amount": pd.Series(dtype=float), "customer_id": pd.Series(dtype=str)}
    if not len(plans):
        return pd.DataFrame(cols)
    applied = con.execute("""
        SELECT y.payment_id, CAST(y.received_date AS DATE) AS received_date, CAST(y.amount AS DOUBLE) AS amount,
               i.customer_id
        FROM raw.finance_payments y JOIN raw.finance_invoices i USING (invoice_id)
        WHERE y.applied_date <= CAST(? AS DATE)""", [as_of]).df()
    unapp = core_views.unapplied_receipts(as_of, con)
    m = duckdb.connect()
    m.register("a", applied)
    m.register("u", unapp)
    m.register("c", cands if len(cands) else pd.DataFrame({"payment_id": pd.Series(dtype=str),
                                                          "customer_id": pd.Series(dtype=str)}))
    out = m.execute("""
        SELECT payment_id, received_date, amount, customer_id FROM a
        UNION
        SELECT u.payment_id, CAST(u.received_date AS DATE), CAST(u.amount AS DOUBLE), c.customer_id
        FROM u JOIN (SELECT DISTINCT payment_id, customer_id FROM c WHERE customer_id IS NOT NULL) c USING (payment_id)
        WHERE u.payment_id NOT IN (SELECT payment_id FROM a)""").df()
    m.close()
    return out


def build_facts(as_of, con, cfg, sig, cands, blocks, alog, plans: pd.DataFrame | None = None,
                at: str = "morning") -> duckdb.DuckDBPyConnection:
    """Returns an in-memory DuckDB connection holding table `f` (one row per unpaid invoice).
    at='morning' (08:00 run) or 'release' (send-time recheck: tickets before release_hour, same-day receipts)."""
    plans = plans if plans is not None else pd.DataFrame({c: pd.Series(dtype=str) for c in PLAN_COLS})
    if "agreed_on" not in plans.columns:
        plans = plans.assign(agreed_on=pd.Series([None] * len(plans), dtype=object))
    m = duckdb.connect()
    m.register("plans", plans)
    m.register("ppay", plan_payments(as_of, con, cands, plans))
    m.register("inv_raw", core_views.invoice_state(as_of, con))
    m.register("tix", core_views.tickets(as_of, con))
    m.register("sig", sig)
    m.register("cands", cands)
    m.register("blocks", blocks)
    alog = alog.copy() if len(alog) else pd.DataFrame({"ts": pd.Series(dtype=str)})
    for c in ("invoice_id", "action", "user", "note", "item_key"):  # callers may pass a log without the newer columns
        if c not in alog.columns:
            alog[c] = pd.Series([None] * len(alog), dtype=object)
    for c in ("ts", "invoice_id", "action", "user", "note", "item_key"):
        alog[c] = alog[c].astype(object).where(alog[c].notna(), None)
    m.register("alog", alog)
    params = dict(as_of=as_of, hold_min=cfg["hold_min_confidence"], review_min=cfg["review_min_confidence"],
                  unlinked_window=cfg["unlinked_dispute_issue_window_days"], claim_lookback=cfg["payment_claim_lookback_days"],
                  open_prios=cfg["open_escalation_priorities"],
                  courtesy=cfg["courtesy_days_before_due"], phone_after=cfg["phone_after_reminder_days"],
                  sends_enabled=bool(cfg["sends_enabled"]), send_actions=list(SEND_ACTIONS),
                  cutoff_hour=cutoff_hour(cfg, at), same_day=(at == "release"),
                  plan_grace=int(cfg.get("plan_grace_days", 3)), plan_vp_max=int(cfg.get("plan_vp_max_days", 90)), plan_lookback=int(cfg.get("plan_lookback_days", 31)),
                  ar_owner=cfg["people"]["ar_owner"],
                  unclass_on=bool(cfg.get("rules_unclassified_review", False)))
    m.execute("CREATE TABLE f_raw AS " + FACTS_SQL, params)
    m.execute("CREATE TABLE f AS " + ROUTING_SQL,
              dict(email_below=float(cfg.get("call_to_email_below_amount", 0))))
    return m


def cutoff_hour(cfg: dict, at: str = "morning") -> int:
    """Hour of day D up to which tickets count: the 08:00 morning run or the 17:00 release."""
    if at not in ("morning", "release"):
        raise ValueError(f"unknown run {at}")
    return int(cfg.get("release_hour", 17)) if at == "release" else int(cfg.get("morning_cutoff_hour", 8))


# ------------------------------------------------------------------ evaluation
def _fmt(template: str, row: dict) -> str:
    class D(dict):
        def __missing__(self, k):
            return ""
    def clean(v):
        if v is None or (isinstance(v, float) and pd.isna(v)) or v is pd.NaT:
            return ""
        if isinstance(v, (pd.Timestamp, dt.datetime)):
            return v.date().isoformat()
        return v
    vals = {k: clean(v) for k, v in row.items()}
    vals["amount_fmt"] = f"{row.get('amount', 0):,.0f}"
    vals["writeoff_date"] = clean(pd.Timestamp(row["issue_date"]) + pd.Timedelta(days=150)) if row.get("issue_date") is not None else ""
    vals["history_note"] = "" if row.get("n_sends") else " (no reminder history exists before this tool; assuming none was sent)"
    return template.format_map(D(vals))


def evaluate(m: duckdb.DuckDBPyConnection, rules: list[dict], cfg: dict) -> pd.DataFrame:
    """Every rule's condition over every fact row, in DuckDB; winner = lowest priority."""
    hits = []
    for r in rules:
        cond = r["condition_sql"].format(**{k: (str(v).upper() if isinstance(v, bool) else v) for k, v in cfg.items()
                                            if not isinstance(v, (dict, list))})
        hits.append(f"SELECT invoice_id, '{r['rule_id']}' AS rule_id, {r['priority']} AS priority FROM f WHERE {cond}")
    m.execute("CREATE OR REPLACE TABLE hits AS " + " UNION ALL ".join(hits))
    return m.execute("""
        SELECT invoice_id, arg_min(rule_id, priority) AS rule_id,
               string_agg(rule_id, ',' ORDER BY priority) AS rules_matched
        FROM hits GROUP BY 1""").df()


def decide(as_of=AS_OF_DEFAULT, con=None, cfg: dict | None = None, signals: pd.DataFrame | None = None,
           alog: pd.DataFrame | None = None, ticket_mode: str | None = None,
           plans: pd.DataFrame | None = None, at: str = "morning", ai_reader: bool = False,
           ai_live_calls: bool = False) -> pd.DataFrame:
    """ai_reader: apply the AI ticket reader's extra holds (ai_reader.overlay; it can only make a decision more
    careful). Default False: rules only. The engine never reads the switch itself (review I, M2): the app passes
    True only while queue_data.ai_mode() is "live" (Legal cleared, Dana chose Holds live); the evaluation, the CLI
    and every other caller get rules only unless they say otherwise. ai_live_calls: let the overlay call the live
    reader for uncached tickets (also needs an API key and Legal's flag); the replay page never sets it.
    plans: imported payment plans (customer_id, instalment_due_date, amount). None reads the file named by
    config payment_plans_file (state/, written by plans.py); pass an empty frame to ignore it (the replay does).
    at: 'morning' (the 08:00 queue) or 'release' (what the 17:00 release sees; use release_check)."""
    import ticket_signals as ts
    as_of = dt.date.fromisoformat(str(as_of))
    cfg = cfg or load_config()
    own = con is None
    con = con or core_views.connect()
    try:
        rules = load_rules()
        sig = signals if signals is not None else ts.ticket_signals(as_of, con, mode=ticket_mode, cfg=cfg)
        cands, blocks, pay_src = payment_evidence(as_of, con, same_day=(at == "release"))
        alog = alog if alog is not None else action_log(as_of)
        plans = plans if plans is not None else load_plans(cfg=cfg)
        m = build_facts(as_of, con, cfg, sig, cands, blocks, alog, plans, at=at)
        win = evaluate(m, rules, cfg)
        facts = m.execute("SELECT * FROM f").df()
        quotes = {r["rule_id"]: r for r in rules}
        cfg_vals = {k: v for k, v in cfg.items() if not isinstance(v, (dict, list))}  # config numbers usable in reasons
        docs = {}
        rows = []
        for f in facts.merge(win, on="invoice_id").to_dict("records"):
            r = quotes[f["rule_id"]]
            src = r["policy_source"]
            docs.setdefault(src, policy_text(src, con))
            stage = f["stage"] if r["stage"] in ("from_facts", "any") else r["stage"]
            if r["stage"] == "any":
                stage = f["stage"] or "none"
            pe = f.get("pay_evidence") if isinstance(f.get("pay_evidence"), str) else ""
            ev = [x for x in [pe.split(" ")[0] if pe and pe.startswith("PAY") else None,
                              f.get("escalation_tickets"), f.get("dispute_tickets"), f.get("claim_tickets"),
                              f.get("unclear_tickets"), f.get("open_escalation_tickets"),
                              f.get("account_dispute_tickets") if r["rule_id"] == "HOLD_ACCOUNT_DISPUTE" else None] if isinstance(x, str) and x]
            hold_since = {"HOLD_POSSIBLE_PAYMENT": f.get("pay_since"), "HOLD_DISPUTE": f.get("dispute_since"),
                          "ESCALATE_LEGAL_CHARGEBACK_CANCEL": f.get("escalation_since"),
                          "HOLD_CARD_RETRY_WINDOW": f.get("issue_date"), "HOLD_BY_PERSON": f.get("held_on"),
                          "HOLD_ACCOUNT_DISPUTE": f.get("account_dispute_since"),
                          "HOLD_TICKET_UNREAD": f.get("unclear_since"), "HOLD_PAYMENT_PLAN": f.get("plan_since")}.get(r["rule_id"])
            if r["outcome"] in ("hold", "escalate") and (hold_since is None or pd.isna(hold_since)):
                hold_since = as_of
            rows.append(dict(
                as_of=as_of, invoice_id=f["invoice_id"], outcome=r["outcome"], rule_id=r["rule_id"],
                stage=stage or "none", reason=_fmt(r["reason_template"], {**cfg_vals, **f}),
                policy_quote=" ... ".join(r["policy_quote"]), policy_source=src,
                decision_quote=" ... ".join(r.get("decision_quote", [])) or None,
                decision_source=r.get("decision_source"),
                evidence_ids=",".join(sorted(set(",".join(ev).split(",")) - {""})),
                owner=r["owner"].replace("account manager", f.get("account_manager") or "account manager"),
                release_condition=r["release_condition"], queue=r["queue"], rules_matched=f["rules_matched"],
                customer_id=f["customer_id"], customer_name=f["customer_name"], amount=f["amount"],
                days_past_due=f["days_past_due"], is_top50=f["is_top50"], account_manager=f["account_manager"],
                hold_since=hold_since if r["outcome"] in ("hold", "escalate") else None,
                notify_am=f.get("account_manager") if r["outcome"] in ("send", "hold", "human_review") else None,
                linked_dispute=(f"{f['account_dispute_invoices']} ({f['account_dispute_tickets']})"
                                if r["rule_id"] == "HOLD_ACCOUNT_DISPUTE" else None),
                unread_tickets=(f.get("unclear_tickets") or None) if r["rule_id"] == "HOLD_TICKET_UNREAD" else None,
                plan_owner=f.get("plan_owner") if r["rule_id"] in ("HOLD_PAYMENT_PLAN", "REVIEW_PLAN_MISSED") else None,
                plan_item_key=f.get("plan_item_key") if r["rule_id"] == "REVIEW_PLAN_MISSED" else None,
                plan_needs_vp_approval=bool(f.get("plan_needs_vp_approval"))
                if r["rule_id"] in ("HOLD_PAYMENT_PLAN", "REVIEW_PLAN_MISSED") else False,
                replaced_by=f.get("replaced_by"), replaces=f.get("replaces"),
            ))
        dec = pd.DataFrame(rows)
        import ai_reader as air  # noqa: PLC0415
        if ai_reader:  # AI can only add holds to what the rules would send or leave alone
            dec = air.overlay(dec, as_of, con, cfg, alog, at=at, allow_live=ai_live_calls)
        dec = _hold_worklist(dec, as_of, cfg)
        dec["as_of"] = as_of
        for c in ("hold_since", "escalate_on"):
            dec[c] = pd.to_datetime(dec[c]).dt.date
        dec["send_mode"] = cfg["send_mode"]
        dec["needs_click"] = (dec.outcome == "send") & (cfg["send_mode"] == "supervised")
        dec["auto_send_ok"] = (dec.outcome == "send") & (cfg["send_mode"] == "auto") & ~dec.is_top50.astype(bool)
        dec["payment_source"] = pay_src
        dec["ticket_reader"] = sig["reader"].iloc[0] if len(sig) else "none"
        if ai_reader:
            dec["ai_reader"] = "on (saved labels)"
        dec["is_synthetic"] = False
        return dec.sort_values(["outcome", "invoice_id"]).reset_index(drop=True)
    finally:
        if own:
            con.close()


RELEASE_COLS = ["invoice_id", "released", "drop_kind", "release_rule_id", "drop_reason", "evidence_ids"]

SAME_PAYER_SQL = """
-- an unapplied receipt received on or before D from the invoice's own payer (normalised name) for the exact amount
SELECT i.invoice_id, string_agg(DISTINCT r.payment_id, ',' ORDER BY r.payment_id) AS payment_ids
FROM inv i JOIN rec r
  ON abs(CAST(r.amount AS DOUBLE) - CAST(i.amount AS DOUBLE)) < 0.005
 AND regexp_replace(lower(r.payer_name), '[^a-z0-9]', '', 'g') IN (
       regexp_replace(lower(i.customer_name), '[^a-z0-9]', '', 'g'),
       regexp_replace(lower(coalesce(i.customer_name_master, i.customer_name)), '[^a-z0-9]', '', 'g'))
WHERE i.invoice_id IN (SELECT invoice_id FROM pend) AND CAST(r.received_date AS DATE) <= CAST($d AS DATE)
GROUP BY 1
"""

RELEASE_SQL = """
SELECT p.invoice_id,
  (coalesce(r.outcome = 'send', FALSE) OR (r.rule_id = 'REVIEW_NO_VALID_CONTACT' AND p.person_approved)) AND sp.invoice_id IS NULL AND i.invoice_id IS NOT NULL AS released,
  CASE WHEN (coalesce(r.outcome = 'send', FALSE) OR (r.rule_id = 'REVIEW_NO_VALID_CONTACT' AND p.person_approved)) AND sp.invoice_id IS NULL AND i.invoice_id IS NOT NULL THEN NULL
       WHEN i.invoice_id IS NULL OR sp.invoice_id IS NOT NULL OR r.rule_id = 'HOLD_POSSIBLE_PAYMENT'
            THEN 'paid'
       ELSE 'held' END AS drop_kind,
  coalesce(r.rule_id, CASE WHEN i.invoice_id IS NULL THEN 'PAID_IN_LEDGER' END) AS release_rule_id,
  CASE WHEN (coalesce(r.outcome = 'send', FALSE) OR (r.rule_id = 'REVIEW_NO_VALID_CONTACT' AND p.person_approved)) AND sp.invoice_id IS NULL AND i.invoice_id IS NOT NULL THEN NULL
       WHEN i.invoice_id IS NULL THEN 'paid before send: marked paid in the ledger'
       WHEN sp.invoice_id IS NOT NULL THEN 'paid before send: ' || sp.payment_ids || ' from the same payer for the exact amount'
       WHEN r.rule_id = 'HOLD_POSSIBLE_PAYMENT' THEN 'paid before send: ' || coalesce(nullif(r.evidence_ids, ''), 'receipt matched')
       ELSE 'held before send: ' || r.rule_id || coalesce(' (' || nullif(r.evidence_ids, '') || ')', '') END AS drop_reason,
  array_to_string(list_sort(list_filter(list_distinct(string_split(concat_ws(',', nullif(r.evidence_ids, ''), sp.payment_ids), ',')),
                                        lambda x: x <> '')), ',') AS evidence_ids
FROM pend p
LEFT JOIN rdec r USING (invoice_id)
LEFT JOIN sp USING (invoice_id)
LEFT JOIN (SELECT invoice_id FROM inv) i USING (invoice_id)
"""


def release_check(as_of, pending, con=None, cfg: dict | None = None, signals: pd.DataFrame | None = None,
                  alog: pd.DataFrame | None = None, ticket_mode: str | None = None,
                  plans: pd.DataFrame | None = None, ai_reader: bool = False,
                  ai_live_calls: bool = False) -> pd.DataFrame:
    """Send-time recheck at the release (config release_hour, 17:00). `pending`: the sends queued that day
    (at least invoice_id). Re-runs the decision with the day's receipts (received on or before as_of) and tickets
    created before the release hour, plus an exact-amount receipt from the same payer even if the matcher did
    not link it. Returns one row per pending invoice: released, or dropped with drop_kind 'paid' ("paid before
    send") or 'held' (a new hold, for example a dispute that came in during the day). An optional
    `person_approved` column on `pending` lets a REVIEW_NO_VALID_CONTACT invoice go when a person approved it."""
    as_of = dt.date.fromisoformat(str(as_of))
    cfg = cfg or load_config()
    pend = pd.DataFrame({"invoice_id": pd.Series(list(pd.Series(pending["invoice_id"] if isinstance(pending, pd.DataFrame)
                                                                 else pending, dtype=object).dropna().unique()),
                                                  dtype=object)})
    # person_approved (review B M1): Marcus pressed Send on a "Read, then send" item. A REVIEW_NO_VALID_CONTACT
    # decision at the release then goes (he confirmed the recipient); the paid checks and every other hold still apply.
    if isinstance(pending, pd.DataFrame) and "person_approved" in pending.columns:
        pa = pending[["invoice_id", "person_approved"]].dropna(subset=["invoice_id"])
        pa = pa.assign(person_approved=pa["person_approved"].fillna(False).astype(bool))
        pend["person_approved"] = pend["invoice_id"].map(pa.groupby("invoice_id")["person_approved"].any()).fillna(False).astype(bool)
    else:
        pend["person_approved"] = False
    if not len(pend):
        return pd.DataFrame({c: pd.Series(dtype=object) for c in RELEASE_COLS})
    own = con is None
    con = con or core_views.connect()
    try:
        if signals is None:
            import ticket_signals as ts  # noqa: PLC0415
            signals = ts.ticket_signals(as_of, con, mode=ticket_mode, cfg=cfg)
        rdec = decide(as_of, con, cfg=cfg, signals=signals, alog=alog, ticket_mode=ticket_mode, plans=plans, at="release",
                      ai_reader=ai_reader, ai_live_calls=ai_live_calls)
        m = duckdb.connect()
        m.register("pend", pend)
        m.register("rdec", rdec[["invoice_id", "outcome", "rule_id", "evidence_ids"]])
        m.register("inv", core_views.invoice_state(as_of, con).query("is_unpaid_ledger"))
        m.register("rec", core_views.unapplied_receipts(as_of, con))
        m.execute("CREATE TABLE sp AS " + SAME_PAYER_SQL, dict(d=as_of))
        out = m.execute(RELEASE_SQL).df()
        m.close()
        return out[RELEASE_COLS]
    finally:
        if own:
            con.close()


def _hold_worklist(dec: pd.DataFrame, as_of: dt.date, cfg: dict) -> pd.DataFrame:
    """Owner, age and a way out for every hold (human review plan, item 1). Ages computed in DuckDB."""
    p = cfg["people"]
    m = duckdb.connect()
    m.register("d", dec)
    out = m.execute("""
        SELECT d.*,
          CASE WHEN outcome = 'hold' AND rule_id = 'HOLD_DISPUTE' THEN $ar || ' (copy ' || $ana || ')'
               WHEN outcome = 'hold' AND rule_id = 'HOLD_ACCOUNT_DISPUTE' THEN $ar || ' or ' || $ana
               WHEN outcome = 'hold' AND rule_id = 'HOLD_OPEN_ESCALATION' THEN account_manager
               WHEN outcome = 'hold' AND rule_id = 'HOLD_CARD_RETRY_WINDOW' THEN 'billing engine'
               WHEN outcome = 'hold' AND rule_id = 'HOLD_SENDS_PAUSED' THEN $vp
               WHEN outcome = 'hold' AND rule_id = 'HOLD_PAYMENT_PLAN' THEN coalesce(plan_owner, $ar)
               WHEN outcome = 'hold' THEN $ar
               WHEN outcome = 'escalate' THEN owner END AS hold_owner,
          CASE WHEN hold_since IS NOT NULL THEN datediff('day', CAST(hold_since AS DATE), CAST($as_of AS DATE)) END AS hold_age_days,
          -- a payment plan runs for months by design: it does not go to Dana's old-holds list at 14 days
          CASE WHEN outcome = 'hold' AND rule_id NOT IN ('HOLD_CARD_RETRY_WINDOW', 'HOLD_SENDS_PAUSED', 'HOLD_PAYMENT_PLAN')
               THEN CAST(hold_since AS DATE) + CAST($esc AS INTEGER) END AS escalate_on,
          CASE WHEN rule_id = 'HOLD_DISPUTE'
               THEN 'Yes/no for ' || coalesce(account_manager, 'the account manager') || ': has Finance confirmed '
                    || invoice_id || ' was corrected, or has ' || customer_name || ' accepted it?' END AS am_ask
        FROM d""", dict(ar=p["ar_owner"], ana=p["billing_support"], vp=p["vp_finance"], as_of=as_of,
                        esc=cfg["hold_escalate_after_days"])).df()
    m.register("o", out)
    return m.execute("""
        SELECT * REPLACE (
          CASE WHEN escalate_on IS NOT NULL AND escalate_on <= CAST($as_of AS DATE) THEN 'dana'
               -- top 50: Dana's list, never Marcus's queue; the one exception is confirming a bank match (cash application, no customer contact)
               WHEN is_top50 AND queue = 'marcus' AND rule_id <> 'HOLD_POSSIBLE_PAYMENT' THEN 'dana'
               ELSE queue END AS queue),
          escalate_on IS NOT NULL AND escalate_on <= CAST($as_of AS DATE) AS hold_escalated_to_vp
        FROM o""", dict(as_of=as_of)).df()


# ------------------------------------------------------------------ outputs
def outcome_counts(dec: pd.DataFrame) -> pd.DataFrame:
    m = duckdb.connect()
    m.register("d", dec)
    return m.execute("""SELECT outcome, count(*) AS invoices, sum(amount) AS amount FROM d
                        GROUP BY ALL ORDER BY outcome""").df()


def rule_counts(dec: pd.DataFrame) -> pd.DataFrame:
    m = duckdb.connect()
    m.register("d", dec)
    return m.execute("""SELECT rule_id, outcome, count(*) AS invoices, sum(amount) AS amount FROM d
                        GROUP BY ALL ORDER BY rule_id""").df()


# Rules that sit outside the decision table (people, sending and graduation), written under it in docs/rules.md.
RULES_DOC_NOTES = [
    "## Who sends, and when (outside the decision table)",
    "",
    "| Rule | What it does | Source | Where |",
    "|---|---|---|---|",
    "| Supervised by default | Every reminder waits for one click from Marcus, then goes at the 17:00 release if "
    "still unpaid. Only Dana switches the whole desk to automatic (checked in `set_setting`, not only by the disabled"
    " toggle). Even then only courtesy, day7 and failed_card emails that pass every gate below go without a click. | "
    "Dana, human review; review G | `queue_data.run_auto_sends`, `queue_data.is_dana`, config `send_mode` |",
    "| Off switch | Anyone can turn sending off or on; it stops every message, clicked or automatic. Owner: Dana Ruiz"
    " (shown on screen). | COO 2026-12-04 | config `send_switch_owner`, `queue_data.switch_owner` |",
    "| Backup user | Ravi Quill (FP&A Analyst) works Marcus's queue when Marcus is out: same view rules (never the "
    "top 50), same rights (payment-plan hold), a \"covering for Marcus\" banner. | COO 2026-12-04 | config "
    "`backup_users` |",
    "| Who did it | Every action in `state/actions.db` records the person (required); a backup's actions also record "
    "`covering_for`. System actions name the system part (release, tone guard, auto-send, next-morning check). | COO "
    "2026-12-04 | `queue_data.log_action` |",
    "| Courtesy thank-you | A payment that crossed a courtesy note (rule SEND_COURTESY, or sent before the due date) "
    "gets `payment_crossed_courtesy`: a plain thank-you, no \"please ignore our reminder\" line. After an overdue "
    "reminder the note stays `payment_crossed` (\"crossed with your payment\"). Both pass the tone guard. | COO "
    "2026-12-04 | `crossed.py` |",
    "| Graduation | courtesy, day7 and failed_card can go automatic one template at a time: 4 straight completed "
    "weeks in which every send of the template was approved without an edit or a skip, at least 30 clean sends in "
    "those weeks (Maya), 0 payers or disputers chased and 0 tone-check failures in those weeks. The current week "
    "never adds to the run, but an edit, skip, chase or tone failure in it blocks the click. One week with no send of"
    " the template neither counts nor breaks the run; two or more empty weeks in a row (config "
    "`graduation_max_empty_weeks`, 1) end it, so \"4 in a row\" cannot span months. Holiday weeks (config "
    "`graduation_excluded_weeks`: weeks starting 21 and 28 Dec 2026, Maya) neither count nor break the run and do not"
    " use up the empty-week allowance; an edit or a skip in them still breaks it; the tracker shows \"holiday week, "
    "not counted\". Then Dana's click turns on auto for"
    " that template only. Day 21, day 45, second reminders and calls are never eligible and never auto-sent, in "
    "either mode. | COO 2026-12-04; Maya 03:15 | `graduation.py`, config `graduation_templates`, "
    "`graduate_after_weeks`, `graduation_min_clean_sends` |",
    "| $25,000 cap | The cap is per email, not per invoice. One email goes to a customer per template and names every"
    " invoice in the group with the group total; it is auto-sent only if that total is at most $25,000, whatever the "
    "template and in the desk-wide automatic mode too. Otherwise the whole email stays on Marcus's click. One email "
    "per group, never one per invoice. No dollar threshold applies to earning graduation. | Maya 03:22; review G | "
    "config `graduation_max_send_amount`, `queue_data.auto_groups` |",
    "| Auto gates | An email goes without a click only if every invoice in it passes the same gates as a batch "
    "approval: a plain send today (not a review, top 50 or synthetic), tone check passed, the draft builder's "
    "`auto_send` flag on and no review reason (disputed or escalated ticket, inactive or stale bank contact, decision"
    " says human review), contact neither stale nor a fallback, and nothing on hold or escalated for the customer. "
    "One failing invoice keeps the whole email on Marcus's click. | review G | `queue_data.auto_groups` |",
    "| Revert | A wrong chase (a send to a payer or disputer found by the next morning's matcher, ledger or ticket "
    "read) on a template on auto, approved after auto went on (a click made earlier that day does not count), reverts"
    " that template to supervised: logged `auto_reverted` by \"system (next-morning check)\", banner on every screen "
    "for 14 days, the clean-week run restarts. The revert, and Dana's \"Back to supervised\", cancel that template's "
    "auto sends not yet released (`auto_cancelled`, with the reason); each waits for a click again. | COO 2026-12-04 "
    "| `queue_data.check_auto_reverts` |",
    "| Release | Auto sends, like clicks, only queue: the 17:00 release rechecks each against the day's receipts and "
    "tickets and drops a paid or newly held one. It also rechecks graduation: an auto send whose template is no "
    "longer on auto-send, or whose email total is over the cap, is not sent and is logged `auto_cancelled` with the "
    "reason. A grouped auto email goes only if every invoice in it passes. A grouped email a person approved is "
    "rechecked per invoice: a paid or newly held one is dropped from it (logged), the rest go in one email rewritten "
    "for them; none left, no email. An email holding Marcus's edited text is never rewritten: if an invoice in it is "
    "paid or held by the release, nothing goes for that email, the rest are logged `auto_cancelled` (\"paid or held "
    "since you edited; please re-check\") and are back on his list. | COO 2026-12-04; review H | "
    "`queue_data.release`, `engine.release_check` |",
    "| One email per group, clicks too | Supervised mode: the first approval of an invoice in a customer group "
    "(customer, template) queues the email; a later approval in the same group the same day (Send, review, batch, "
    "Send after a Held release) joins that one queued email, never a second copy. Its text names exactly the "
    "invoices approved: the draft when the whole group is approved, else the template rebuilt for them and "
    "tone-checked. A skipped or held invoice is never in a sibling's email. An edited text must name exactly the "
    "invoices in the email, and any Total it shows must be their total, or it is refused. A plain approval never "
    "joins an email holding Marcus's edited text: it is refused with the reason and stays on his list (edit it so the"
    " text names both, or leave it for the next working day). An edit of an invoice already queued is refused with a "
    "message. The queue table and the .eml header name every approver. | open item after review G; review H | "
    "`queue_data.queue_click` |",
    "| Late approvals | Once a customer group's email has gone today, or today's 17:00 release has run, a new approval"
    " is queued for the next working day's release (Monday to Friday), its text built for that day, and the screen, "
    "the queue table (\"queued for 17:00 release on Mon 2 Nov\") and the log say so. Never a second email to the "
    "customer for the group the same day, never an approval left in a release that will not run. | review H | "
    "`queue_data.queue_click`, `queue_data.release_ran`, `queue_data.later_sends` |",
    "| AI ticket reader switch | Off by default. Legal's written sign-off on the data agreement is the condition "
    "(config `ai_legal_cleared`, false): until then the switch is greyed out (\"waits for Legal's written sign-off\")"
    " and nobody can change it. Then only Dana switches it, checked in `set_ai_mode`, not only on screen: Off, Shadow"
    " (Claude's label and its verbatim quote shown beside the rules decision; nothing changes) or Holds live. One store,"
    " `state/ai_reader.json`; every change is logged with the person; reset to Off if Legal's flag is withdrawn. This "
    "is the only gate: config `ticket_reader`, `COLLECTIONS_AI` and API keys cannot put AI into a decision, the engine"
    " is rules-only unless the app passes `ai_reader=True`, and the evaluation never does. No authentication: the "
    "name is a demo identity selector, checked on the server (`require_vp_finance`). A read-only \"AI replay (test "
    "results, July to October)\" view anyone can open shows the saved labels beside the rules and what Holds live "
    "would add; it changes no decision. | COO 2026-12-04 | `queue_data.set_ai_mode`, `ai_reader.mode` |",
    "| AI can only add care | Holds live uses Claude's saved labels (`data/llm_cache/ticket_signals.jsonl`); a live call"
    " only with an API key AND `ai_legal_cleared: true` AND the switch on Shadow or Holds live (never from the replay "
    "page). Only a dispute or complaint label counts, on a ticket that is open or was solved in the last 14 days, and "
    "only for an invoice past due or due within 7 days; the hold dates from the first day both were true, so it sits "
    "in Marcus's lane (top 50 with Dana). It can change only "
    "an invoice the rules would send or leave alone: confident (at or above `hold_min_confidence`) holds the account "
    "(`HOLD_AI_READER`, released only by a person); softer pauses it until Marcus reads the ticket "
    "(`HOLD_AI_READER_UNREAD`). Reason: \"AI reader: <label>, quote: '<evidence>'\". Every rules hold, escalation "
    "and review stands; the AI never releases, sends or removes anything. In Marcus's queue each AI-added hold shows "
    "the quote inline with one-click Release. | COO 2026-12-04; Maya | `ai_reader.overlay`, `engine.decide` |",
    "| AI checker | Before any AI label reaches Marcus, rules confirm the quoted words appear verbatim in the ticket "
    "and the ticket's account matches the customer (and any invoice it names). A failed read gets one retry with the "
    "reason passed back; failing again it goes to Marcus as \"AI read failed check\" with no hold. The reader prompt "
    "stays fixed for the quarter. | Maya 2026-12-04 | `ai_reader.check`, `ai_reader.labels` |",
    "| Shadow quarter and go-live bar | Shadow runs `ai_shadow_days` (90). The bar is written in config "
    "`ai_shadow_bar` before it starts and shown read-only on Dana's screen: a real complaint is quoted words showing "
    "the customer disputing or complaining about the invoice or service, judged by Marcus, checked by Dana; holds go "
    "live if at least 1 real catch the rules missed and no more than 10 false alarms per real catch. A Support "
    "reviewer (Ana or the Head of Support) reads the judged AI holds weekly. Decided once at the end; Dana signs; zero"
    " real catches returns the switch to Off. | Maya 2026-12-04 | config `ai_shadow_bar`, `queue_data.shadow_status` |",
    "| Labelled examples | Each judgment of an AI hold (real complaint or false alarm) is stored in "
    "`state/ai_judgments.db`: ticket id, the quoted sentence, the call, who, when; never the whole ticket. Never "
    "fed back into the reader; used only after the go-live decision, under Legal's sign-off. Deleted when older than "
    "`ai_example_retention_days` (365, proposed to Legal) or when the ticket is no longer in the tickets export "
    "(checked on every daily run: morning load, 17:00 release, run.sh), whichever comes first, and the judgment is "
    "scrubbed from the action log and the ignored-labels log too; Dana can delete one by hand. Every deletion is "
    "logged by example number. | Maya"
    " 2026-12-04 | `queue_data.record_judgment`, `purge_judgments`, `delete_judgment` |",
    "| Email signer | Customer emails are signed by the desk owner on the send day: config `desk_owner` (Priya Nair "
    "from day one) and the dated `desk_owner_schedule` (Marcus Bell from 1 March 2027; Priya again after her leave). "
    "Only the signature follows it; the AR owner, his queue and his hours stay Marcus's. | Maya 2026-12-04 | "
    "`drafting.signer` |",
    "| Renewals (pilot) | Read-only tab, held back from account managers until collections runs cleanly: Dana's view "
    "only, behind config `renewals_tab_enabled`. No button sends or changes anything. | COO 2026-12-04 | "
    "`queue_data.renewals_tab_visible`, `renewals/desk_tab.py` |",
]


def write_rules_doc(dec: pd.DataFrame, as_of, path: Path = TOOL / "docs" / "rules.md") -> None:
    rules = load_rules()
    m = duckdb.connect()
    m.register("d", dec)
    cnt = dict(m.execute("SELECT rule_id, count(*) FROM d GROUP BY 1").fetchall())
    lines = [f"# Collections rules (generated by engine.py for {as_of})", "",
             "Priority order; the first matching rule decides. Count = unpaid invoices it decides today.", "",
             "| Priority | Rule | Outcome | Owner | Policy source | Policy quote | Count today |",
             "|---|---|---|---|---|---|---|"]
    for r in rules:
        q = " ... ".join(r["policy_quote"]).replace("|", "/")
        lines.append(f"| {r['priority']} | `{r['rule_id']}` | {r['outcome']} | {r['owner']} | {r['policy_source']} | {q} | {cnt.get(r['rule_id'], 0)} |")
    lines += ["", *RULES_DOC_NOTES]
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("\n".join(lines) + "\n")


def decisions_for(as_of=AS_OF_DEFAULT) -> pd.DataFrame:
    """Hook for the queue UI (queue_data.LIVE_HOOKS)."""
    return decide(as_of, ai_reader=False)


def main(argv=None):
    import ticket_signals as ts
    ap = argparse.ArgumentParser()
    ap.add_argument("--as-of", default=str(AS_OF_DEFAULT))
    ap.add_argument("--ticket-mode", default="rules", choices=["rules"])   # review I: rules only from the CLI
    a = ap.parse_args(argv)
    as_of = dt.date.fromisoformat(a.as_of)
    cfg = load_config()
    con = core_views.connect()
    sig = ts.ticket_signals(as_of, con, mode=a.ticket_mode, cfg=cfg)
    dec = decide(as_of, con, cfg, signals=sig, ai_reader=False)
    OUT.mkdir(parents=True, exist_ok=True)
    dec.to_parquet(OUT / "decisions.parquet", index=False)
    sig.to_parquet(OUT / "ticket_signals.parquet", index=False)
    write_rules_doc(dec, as_of)
    pd.set_option("display.width", 200)
    print(f"as_of {as_of}  reader {sig['reader'].iloc[0]}  send_mode {cfg['send_mode']}")
    print(outcome_counts(dec).to_string(index=False))
    print(rule_counts(dec).to_string(index=False))


if __name__ == "__main__":
    main()
