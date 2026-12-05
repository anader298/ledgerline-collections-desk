"""Interim stand-ins for workstreams B and D, used by the queue UI only when
their real outputs are missing for the chosen as_of date. Workstream C's
matcher is used live (matching.py), so there is no matching stand-in.

All logic is DuckDB SQL over the contract frames (hard rule: all math in
DuckDB). Every frame carries the contract columns plus `source = 'fixture'`
and the UI shows a banner while any of them is in use. The logic is simple
and conservative; it exists so the screens can be built and demoed, not to
replace the decision engine. Real records only; nothing is written to disk.
"""
from __future__ import annotations

import duckdb
import pandas as pd

ESC_RX = r"(?i)chargeback|regulator|consumer affairs|attorney|lawyer|legal action|terminat"
PAY_RX = r"(?i)already paid|we paid|payment (was )?sent|remitted"

POLICY = {
    "dispute": ("docs/collections_policy.md", "Do not chase an invoice the customer has disputed, or a customer with an open support escalation, until the account manager says so."),
    "escalation": ("docs/sla_policy.md", "Tickets that mention legal action, a regulator, a chargeback or cancellation go to the Head of Support within one hour."),
    "payment": ("Maya Lindqvist (COO), MAYA_LOG.md", "Unmatched payment from the customer must block every reminder to that customer until resolved."),
    "card_retry": ("docs/billing_engine_rewrite_2026.md", "Three retries over seven days, with an email to the client after each"),
    "d90": ("docs/process_maps.md", "Still unpaid at 90 days? Escalate to VP Finance"),
    "card_writeoff": ("docs/collections_policy.md", "Card invoices unpaid after 150 days are written off automatically."),
    "top50": ("docs/collections_policy.md", "Nothing goes to one of the 50 largest accounts without a person reading it first."),
    "phone": ("docs/process_maps.md", "Paid within 14 days? no: Phone call, offer payment plan"),
    "stale": ("docs/collections_policy.md", "Tell the account manager before finance contacts one of their accounts."),
    "stage": ("docs/collections_policy.md", "Reminders: a courtesy note 5 days before the due date, then at 7, 21 and 45 days past due."),
}


def _con(**frames):
    con = duckdb.connect()
    for k, v in frames.items():
        con.register(k, v)
    pol = pd.DataFrame([(k, s, q) for k, (s, q) in POLICY.items()], columns=["pkey", "policy_source", "policy_quote"])
    con.register("policy", pol)
    return con


def ticket_signals(as_of, inv: pd.DataFrame, tix: pd.DataFrame) -> pd.DataFrame:
    t = tix.copy()
    t["ids"] = t.invoice_ids_mentioned.map(lambda v: ",".join(list(v)) if v is not None and len(v) else "")
    con = _con(inv=inv, t=t)
    return con.execute(f"""
    WITH u AS (SELECT invoice_id, customer_id FROM inv WHERE is_unpaid_ledger),
    tt AS (SELECT ticket_id, customer_id, subject || chr(10) || body AS txt, ids FROM t
           WHERE customer_id IN (SELECT customer_id FROM u)),
    esc AS (SELECT ticket_id, customer_id, NULL::VARCHAR AS invoice_id, 'escalation' AS signal, 0.9 AS confidence,
                   regexp_extract(txt, '[^.!?\\n]*(' || '{ESC_RX[4:]}' || ')[^.!?\\n]*', 0, 'i') AS evidence_quote
            FROM tt WHERE regexp_matches(txt, '{ESC_RX[4:]}', 'i')),
    ment AS (SELECT ticket_id, customer_id, unnest(string_split(ids, ',')) AS invoice_id, txt FROM tt WHERE ids <> ''),
    disp AS (SELECT m.ticket_id, m.customer_id, m.invoice_id, 'dispute' AS signal, 0.8 AS confidence,
                    regexp_extract(m.txt, '[^.!?\\n]*' || m.invoice_id || '[^.!?\\n]*', 0) AS evidence_quote
             FROM ment m JOIN u USING (invoice_id)),
    paid AS (SELECT ticket_id, customer_id, NULL::VARCHAR, 'payment_claim', 0.6,
                    regexp_extract(txt, '[^.!?\\n]*(' || '{PAY_RX[4:]}' || ')[^.!?\\n]*', 0, 'i')
             FROM tt WHERE regexp_matches(txt, '{PAY_RX[4:]}', 'i') AND ticket_id NOT IN (SELECT ticket_id FROM disp))
    SELECT *, 'rule' AS method, 'fixture' AS source FROM (SELECT * FROM esc UNION ALL SELECT * FROM disp UNION ALL SELECT * FROM paid)
    """).df().assign(evidence_quote=lambda d: d.evidence_quote.str.strip())


def decisions(as_of, inv: pd.DataFrame, sig: pd.DataFrame, mc: pd.DataFrame, tix: pd.DataFrame) -> pd.DataFrame:
    mc = mc if len(mc) else pd.DataFrame(columns=["payment_id", "invoice_id", "customer_id", "band",
                                                   "block_customer_reminders", "received_date"])
    con = _con(inv=inv, sig=sig, mc=mc, tix=tix)
    return con.execute("""
    WITH u AS (SELECT * FROM inv WHERE is_unpaid_ledger),
    esc AS (SELECT s.customer_id, string_agg(DISTINCT s.ticket_id, ',') AS ids, min(t.created_at)::DATE AS since
            FROM sig s JOIN tix t USING (ticket_id) WHERE s.signal = 'escalation' GROUP BY 1),
    disp AS (SELECT s.invoice_id, string_agg(DISTINCT s.ticket_id, ',') AS ids, min(t.created_at)::DATE AS since
             FROM sig s JOIN tix t USING (ticket_id) WHERE s.signal = 'dispute' GROUP BY 1),
    pay AS (SELECT customer_id, string_agg(DISTINCT payment_id, ',') AS ids, min(received_date)::DATE AS since
            FROM mc WHERE coalesce(block_customer_reminders, true) AND customer_id IS NOT NULL GROUP BY 1),
    x AS (
      SELECT u.*, esc.ids AS esc_ids, esc.since AS esc_since, disp.ids AS disp_ids, disp.since AS disp_since,
             pay.ids AS pay_ids, pay.since AS pay_since,
             CAST(? AS DATE) AS d0,
             CASE
               WHEN esc.ids IS NOT NULL THEN 'esc'
               WHEN pay.ids IS NOT NULL THEN 'pay'
               WHEN disp.ids IS NOT NULL THEN 'disp'
               WHEN payment_method = 'card' AND card_retry_until >= CAST(? AS DATE) THEN 'retry'
               WHEN payment_method = 'card' AND days_past_due >= 120 THEN 'card_wo'
               WHEN days_past_due >= 90 THEN 'd90'
               WHEN is_top50 AND days_past_due > 0 THEN 'top50'
               WHEN days_past_due IN (7, 21, 45) OR (days_past_due = -5 AND payment_method <> 'card')
                    OR (payment_method = 'card' AND card_retry_until::DATE + 1 = CAST(? AS DATE))
                 THEN CASE WHEN contact_is_stale THEN 'stale' ELSE 'send' END
               WHEN days_past_due IN (35, 59) THEN 'phone'
               ELSE 'none' END AS k,
             CASE WHEN days_past_due = -5 THEN 'courtesy'
                  WHEN payment_method = 'card' AND days_past_due < 7 THEN 'failed_card'
                  ELSE 'day_' || days_past_due END AS stg
      FROM u LEFT JOIN esc USING (customer_id) LEFT JOIN disp USING (invoice_id) LEFT JOIN pay USING (customer_id))
    SELECT d0 AS as_of, invoice_id,
      CASE k WHEN 'esc' THEN 'escalate' WHEN 'card_wo' THEN 'escalate' WHEN 'd90' THEN 'escalate'
             WHEN 'pay' THEN 'hold' WHEN 'disp' THEN 'hold' WHEN 'retry' THEN 'hold'
             WHEN 'top50' THEN 'human_review' WHEN 'stale' THEN 'human_review' WHEN 'phone' THEN 'human_review'
             WHEN 'send' THEN 'send' ELSE 'no_action' END AS outcome,
      CASE k WHEN 'esc' THEN 'ESCALATE_LEGAL_CHARGEBACK_CANCEL' WHEN 'card_wo' THEN 'ESCALATE_CARD_WRITEOFF_RISK'
             WHEN 'd90' THEN 'ESCALATE_90_DAYS' WHEN 'pay' THEN 'HOLD_POSSIBLE_PAYMENT' WHEN 'disp' THEN 'HOLD_DISPUTE'
             WHEN 'retry' THEN 'HOLD_CARD_RETRY_WINDOW' WHEN 'top50' THEN 'REVIEW_TOP50'
             WHEN 'stale' THEN 'REVIEW_NO_VALID_CONTACT' WHEN 'phone' THEN 'REVIEW_CALL_PAYMENT_PLAN'
             WHEN 'send' THEN 'SEND_' || upper(stg) ELSE 'NO_ACTION' END AS rule_id,
      CASE WHEN k IN ('send', 'stale') THEN stg END AS stage,
      CASE k
        WHEN 'esc' THEN 'Customer raised a legal, regulator, chargeback or termination issue (' || esc_ids || ').'
        WHEN 'pay' THEN 'A bank receipt that may be theirs is not applied yet (' || pay_ids || '); every reminder to them waits.'
        WHEN 'disp' THEN 'Customer disputed this invoice in ' || disp_ids || '. A solved ticket does not release it.'
        WHEN 'retry' THEN 'Card retries run until ' || card_retry_until::DATE || '; the billing engine emails the client.'
        WHEN 'card_wo' THEN 'Card invoice ' || days_past_due || ' days late; automatic write-off at 150 days.'
        WHEN 'd90' THEN days_past_due || ' days past due.'
        WHEN 'top50' THEN 'Top 50 account (ARR rank ' || arr_rank || '), ' || days_past_due || ' days late.'
        WHEN 'stale' THEN 'Reminder due, but a departed contact still gets invoice emails (' || stale_contacts || ').'
        WHEN 'phone' THEN 'Unpaid 14 days after the day ' || (days_past_due - 14) || ' reminder.'
        WHEN 'send' THEN replace(stg, '_', ' ') || ' reminder due today; no earlier reminder in the action log.'
        ELSE 'No reminder stage falls today.' END AS reason,
      p.policy_quote, p.policy_source,
      CASE k WHEN 'esc' THEN esc_ids WHEN 'pay' THEN pay_ids WHEN 'disp' THEN disp_ids END AS evidence_ids,
      CASE k WHEN 'esc' THEN 'Sam Whitfield (Head of Support)' WHEN 'card_wo' THEN 'Dana Ruiz' WHEN 'd90' THEN 'Dana Ruiz'
             WHEN 'top50' THEN 'Dana Ruiz' WHEN 'disp' THEN account_manager WHEN 'retry' THEN 'billing engine'
             WHEN 'send' THEN 'tool' WHEN 'none' THEN NULL ELSE 'Marcus Bell' END AS owner,
      CASE k WHEN 'esc' THEN 'Head of Support closes the escalation and the account manager says to resume.'
             WHEN 'pay' THEN 'Marcus confirms which invoice the receipt pays.'
             WHEN 'disp' THEN 'Finance confirms the invoice was corrected, or the customer accepted it.'
             WHEN 'retry' THEN 'Retry window ends ' || card_retry_until::DATE || '.'
             WHEN 'card_wo' THEN 'VP Finance decides: write off, plan or keep chasing.'
             WHEN 'd90' THEN 'VP Finance decides the next step.' END AS release_condition,
      CASE k WHEN 'esc' THEN esc_since WHEN 'pay' THEN pay_since WHEN 'disp' THEN disp_since
             WHEN 'retry' THEN due_date::DATE END AS hold_since,
      'fixture' AS source
    FROM x LEFT JOIN policy p ON p.pkey = CASE k WHEN 'esc' THEN 'escalation' WHEN 'pay' THEN 'payment'
         WHEN 'disp' THEN 'dispute' WHEN 'retry' THEN 'card_retry' WHEN 'card_wo' THEN 'card_writeoff'
         WHEN 'd90' THEN 'd90' WHEN 'top50' THEN 'top50' WHEN 'stale' THEN 'stale' WHEN 'phone' THEN 'phone'
         ELSE 'stage' END
    ORDER BY invoice_id
    """, [as_of, as_of, as_of]).df()


def drafts(as_of, inv: pd.DataFrame, dec: pd.DataFrame) -> pd.DataFrame:
    con = _con(inv=inv, dec=dec)
    return con.execute("""
    SELECT CAST(? AS DATE) AS as_of, d.invoice_id, 'fixture_' || coalesce(d.stage, lower(d.rule_id)) AS template_id,
      i.contact_name AS to_name, i.contact_email AS to_email,
      'Invoice ' || d.invoice_id || ' from Ledgerline' AS subject,
      'Hi ' || i.contact_first_name || ',' || chr(10) || chr(10) ||
      CASE WHEN i.days_past_due < 0
        THEN 'A quick note that invoice ' || d.invoice_id || ' for $' || format('{:,.0f}', i.amount) || ' is due on ' || strftime(i.due_date, '%d %B %Y') || '.'
        ELSE 'Invoice ' || d.invoice_id || ' for $' || format('{:,.0f}', i.amount) || ', due on ' || strftime(i.due_date, '%d %B %Y') || ', is now ' || i.days_past_due || ' days past due.' END
      || ' If it is already on its way, thank you and please ignore this note. If anything on the invoice looks wrong, reply here and we will sort it out first.'
      || chr(10) || chr(10) || 'Kind regards,' || chr(10) || 'Marcus Bell' || chr(10) || 'Finance, Ledgerline' AS body,
      true AS tone_pass, '' AS tone_flags, false AS ai_used, 'fixture' AS source
    FROM dec d JOIN inv i USING (invoice_id) WHERE d.outcome IN ('send', 'human_review')
    """, [as_of]).df()
