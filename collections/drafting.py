"""Workstream D: message drafting.

    .venv/bin/python -I tool/collections/drafting.py --as-of 2026-10-31

Reads (read only): tool/build/collections.duckdb (A's contract macros) and
tool/build/out/decisions.parquet (B). If B's file is missing, a labelled stub
decision set is built in DuckDB (decision_source = 'stub') so D can run alone.

Writes:
  tool/build/out/drafts.parquet           customer drafts, one row per invoice
                                          (send and human_review decisions only)
  tool/build/out/internal_drafts.parquet  call briefs for Dana, post-call emails,
                                          dispute notices (Marcus, cc Ana),
                                          account manager notices
  tool/build/out/drafts_preview.md        a readable sample of each kind

All amounts, totals, day counts and dates come from DuckDB queries over the
record; Python only formats them. Every draft goes through tone.check; a draft
that fails is never rewritten, it is routed to a person (review_required).
AI (llm.py) is optional and off by default; an AI draft that fails the guard
falls back to the template.
"""
from __future__ import annotations

import argparse
import datetime as dt
import hashlib
import re
import sys
from pathlib import Path

import duckdb
import pandas as pd

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import llm  # noqa: E402
import tone  # noqa: E402

TOOL = HERE.parent
DB = TOOL / "build" / "collections.duckdb"
OUT = TOOL / "build" / "out"
TEMPLATES = TOOL / "templates"
AS_OF_DEFAULT = dt.date(2026, 10, 31)

AI_SUMMARY = OUT / "ai_eval_summary.parquet"  # written by ai_eval.py score

AR_OWNER = "Marcus Bell"   # the AR owner (internal notices, his queue); the customer-facing signer is signer()
BILLING_SUPPORT = "Ana Duarte"
VP_FINANCE = "Dana Ruiz"

STAGE_LABEL = {"courtesy": "courtesy reminder", "day7": "7-day reminder",
               "day21": "21-day reminder", "day45": "45-day reminder (Dana will call)",
               "failed_card": "failed card follow-up",
               "second_reminder": "second reminder (instead of a call, COO 2026-12-04)"}


# ---------------------------------------------------------------- templates

def load_template(tid: str) -> dict:
    text = (TEMPLATES / f"{tid}.md").read_text()
    meta = {}
    if text.startswith("---"):
        _, head, text = text.split("---", 2)
        for line in head.strip().splitlines():
            k, _, v = line.partition(":")
            meta[k.strip()] = v.strip()
    text = text.strip("\n")
    first, _, body = text.partition("\n")
    assert first.startswith("Subject:"), tid
    return {"id": tid, "meta": meta, "subject": first[len("Subject:"):].strip(),
            "body": body.strip("\n") + "\n"}


def render(tpl: dict, values: dict) -> tuple[str, str]:
    def sub(s):
        return re.sub(r"\{\{(\w+)\}\}", lambda m: str(values[m.group(1)]) if m.group(1) in values else m.group(0), s)
    return sub(tpl["subject"]), sub(tpl["body"])


# ---------------------------------------------------------------- formatting only

def fmt_money(x) -> str:
    return f"${float(x):,.2f}"


def fmt_date(d) -> str:
    d = pd.Timestamp(d)
    return f"{d:%B} {d.day}, {d.year}"


def invoice_block(rows: pd.DataFrame, total, with_days=True) -> str:
    lines = []
    for r in rows.itertuples():
        line = f"- {r.invoice_id}: {fmt_money(r.amount)}, due {fmt_date(r.due_date)}"
        if with_days and r.days_past_due > 0:
            line += f" ({int(r.days_past_due)} days past due)"
        lines.append(line)
    if len(rows) > 1:
        lines.append(f"- Total: {fmt_money(total)}")
    return "\n".join(lines)


def invoice_ref(rows: pd.DataFrame) -> str:
    ids = list(rows.invoice_id)
    return ids[0] if len(ids) == 1 else ", ".join(ids[:-1]) + " and " + ids[-1]


def parse_stale(s) -> list[tuple[str, str]]:
    if not isinstance(s, str) or not s.strip():
        return []
    out = []
    for part in re.split(r";\s*", s):
        m = re.match(r"\s*(.*?)\s*<([^>]+)>", part)
        if m:
            out.append((m.group(1), m.group(2)))
    return out


# ---------------------------------------------------------------- data (DuckDB)

def ai_allowed_templates() -> set[str]:
    """Templates where a blind A/B (ai_eval.py) showed the AI sentence wins. Empty = AI never used."""
    if not AI_SUMMARY.exists():
        return set()
    return {r[0] for r in duckdb.execute(
        "SELECT template_id FROM read_parquet(?) WHERE ai_allowed", [str(AI_SUMMARY)]).fetchall()}


def connect():
    return duckdb.connect(str(DB), read_only=True)


STUB_DECISIONS_SQL = """
WITH inv AS (SELECT * FROM core.invoice_state(CAST($as_of AS DATE)) WHERE is_unpaid_ledger),
t AS (SELECT * FROM core.tickets(CAST($as_of AS DATE))),
disp AS (SELECT DISTINCT unnest(invoice_ids_mentioned) AS invoice_id FROM t),
esc AS (SELECT DISTINCT customer_id FROM t
        WHERE regexp_matches(lower(subject || ' ' || body),
              'chargeback|regulator|consumer affairs|terminat|attorney|small claims')),
rec AS (SELECT * FROM core.unapplied_receipts(CAST($as_of AS DATE))),
paidish AS (SELECT DISTINCT i.customer_id FROM inv i JOIN rec r
            ON lower(r.payer_name) LIKE '%' || lower(split_part(i.customer_name, ' ', 1)) || '%')
SELECT CAST($as_of AS DATE) AS as_of, i.invoice_id,
  CASE WHEN i.invoice_id IN (SELECT invoice_id FROM disp) THEN 'hold'
       WHEN i.customer_id IN (SELECT customer_id FROM esc) THEN 'escalate'
       WHEN i.customer_id IN (SELECT customer_id FROM paidish) THEN 'hold'
       WHEN i.payment_method = 'card' AND CAST($as_of AS DATE) <= i.card_retry_until THEN 'no_action'
       WHEN i.days_past_due >= 90 THEN 'escalate'
       WHEN i.is_top50 AND i.days_past_due >= -5 THEN 'human_review'
       WHEN i.payment_method = 'card' AND i.status_asof = 'payment_failed' THEN 'send'
       WHEN i.payment_method <> 'card' AND i.days_past_due BETWEEN -5 AND 0 THEN 'send'
       WHEN i.days_past_due >= 7 THEN 'send'
       ELSE 'no_action' END AS outcome,
  CASE WHEN i.invoice_id IN (SELECT invoice_id FROM disp) THEN 'stub_dispute'
       WHEN i.customer_id IN (SELECT customer_id FROM esc) THEN 'stub_escalation'
       WHEN i.customer_id IN (SELECT customer_id FROM paidish) THEN 'stub_unapplied_receipt'
       ELSE 'stub_stage' END AS rule_id,
  NULL AS stage, 'stub decision (workstream B output not found)' AS reason
FROM inv i
"""


def load_decisions(con, as_of) -> tuple[pd.DataFrame, str]:
    p = OUT / "decisions.parquet"
    if p.exists():
        d = con.execute("SELECT * FROM read_parquet(?) WHERE CAST(as_of AS DATE) = CAST(? AS DATE)",
                        [str(p), as_of]).df()
        if len(d):
            return d, "workstream_b"
    return con.execute(STUB_DECISIONS_SQL, {"as_of": as_of}).df(), "stub"


INVOICE_FACTS_SQL = """
SELECT i.*,
  c.signup_date,
  date_diff('year', c.signup_date, CAST($as_of AS DATE)) AS tenure_years,
  ct.status AS contact_status,
  h.n_paid, h.median_days_late, h.median_days_late_noncard, h.pct_late,
  h.last_payment_date, h.n_paid_21plus_late, h.n_written_off
FROM core.invoice_state(CAST($as_of AS DATE)) i
LEFT JOIN raw.customers_customers c USING (customer_id)
LEFT JOIN raw.customers_contacts ct ON lower(ct.email) = lower(i.contact_email) AND ct.customer_id = i.customer_id
LEFT JOIN core.customer_pay_history(CAST($as_of AS DATE)) h USING (customer_id)
WHERE i.is_unpaid_ledger
"""

# one row per (customer, template): totals and counts computed here, not in Python
GROUP_SQL = """
SELECT customer_id, template_id,
  count(*) AS n_invoices,
  round(sum(amount), 2) AS total_amount,
  min(issue_date) AS min_issue, max(card_retry_until) AS max_retry_until,
  max(days_past_due) AS max_dpd
FROM work GROUP BY ALL ORDER BY customer_id, template_id
"""

TICKETS_SQL = """
SELECT ticket_id, customer_id, created_at, CAST(created_at AS DATE) AS created_date, status_asof,
  coalesce(category, 'uncategorised') AS category, priority, subject, body, invoice_ids_mentioned,
  len(invoice_ids_mentioned) > 0 AS names_invoice
FROM core.tickets(CAST($as_of AS DATE))
WHERE customer_id IN (SELECT unnest($cids))
ORDER BY customer_id, created_at DESC
"""


def template_for(row) -> str | None:
    """Stage from B when it names one; otherwise from the record."""
    st = str(row.get("stage") or "").lower().replace(" ", "").replace("_", "")
    if "second" in st:  # COO 2026-12-04: a call under $1,000 becomes a second email in the softened voice
        return "second_reminder"
    if "fail" in st or "card" in st:
        return "failed_card"
    for key, tid in (("courtesy", "courtesy"), ("45", "day45"), ("21", "day21"), ("7", "day7")):
        if key in st:
            return tid
    if row["payment_method"] == "card":
        if row["status_asof"] == "payment_failed":
            return "failed_card"
        return None  # cards are charged on the invoice date; no courtesy note
    dpd = int(row["days_past_due"])
    if dpd <= 0:
        return "courtesy" if dpd >= -5 else None
    if dpd >= 45:
        return "day45"
    if dpd >= 21:
        return "day21"
    if dpd >= 7:
        return "day7"
    return None


def guard_ctx(rows: pd.DataFrame, g, audience="customer", **extra) -> dict:
    r0 = rows.iloc[0]
    ctx = {
        "audience": audience,
        "invoices": rows[["invoice_id", "amount", "due_date", "issue_date", "days_past_due",
                          "card_retry_until"]].to_dict("records"),
        "customer_names": [r0.customer_name, r0.customer_name_master],
        "expected_first_name": r0.contact_first_name,
        "contact_email": r0.contact_email,
        "to_email": r0.contact_email,
        "stale_contacts": parse_stale(r0.stale_contacts),
        "extra_amounts": [g.total_amount],
        "extra_dates": [],
        "extra_days": [],
    }
    for k, v in extra.items():
        ctx[k] = ctx.get(k, []) + v if isinstance(v, list) and isinstance(ctx.get(k), list) else v
    return ctx


def _cfg() -> dict:
    try:
        import yaml_cache  # noqa: PLC0415
        return yaml_cache.load(HERE / "config.yaml") or {}
    except Exception:
        return {}


def signer(as_of=None, cfg: dict | None = None) -> str:
    """Who signs customer emails on as_of (Maya, 2026-12-04): config desk_owner (Priya Nair runs the desk from day
    one), changed by the dated config desk_owner_schedule (Marcus Bell from March, Priya again after her leave). The
    latest schedule entry on or before as_of wins; before the first one, desk_owner."""
    import desk_calendar  # noqa: PLC0415  (one reading of the schedule for signatures, disputes and re-watch)
    cfg = _cfg() if cfg is None else cfg
    d = dt.date.fromisoformat(str(as_of)[:10]) if as_of is not None and not pd.isna(as_of) else dt.date.today()
    return desk_calendar.owner_on(d, dict(cfg, desk_owner=cfg.get("desk_owner") or AR_OWNER))


def base_values(rows: pd.DataFrame, g, with_days=True, as_of=None) -> dict:
    r0 = rows.iloc[0]
    many = len(rows) > 1
    return {
        "first_name": r0.contact_first_name,
        "company": r0.customer_name,
        "invoice_word": "invoices" if many else "invoice",
        "is_are": "are" if many else "is",
        "it_them": "them" if many else "it",
        "invoice_ref": invoice_ref(rows),
        "invoice_block": invoice_block(rows, g.total_amount, with_days),
        "sender_name": signer(as_of),
        "to_name": r0.contact_name,
        "to_email": r0.contact_email,
        "account_manager": r0.account_manager,
        "am_first_name": str(r0.account_manager).split()[0],
        "contact_role": r0.contact_role,
    }


def _insert_after_greeting(body: str, sentence: str) -> str:
    head, sep, rest = body.partition("\n\n")
    return head + sep + sentence.strip() + "\n\n" + rest


def draft_hash(subject, body) -> str:
    return hashlib.sha256((subject + "\n" + body).encode()).hexdigest()[:16]


# ---------------------------------------------------------------- internal pieces

def _ask_sentence(body: str) -> str | None:
    """The customer's own request sentence, by verb priority (imperatives first)."""
    sents = [s.strip() for s in re.split(r"(?<=[.!?])\s+", body.replace("\n", " ")) if s.strip()]
    for verb in (r"reissue", r"re-?send", r"remove", r"correct(ed|ion)?\b", r"void", r"recalculat",
                 r"revised", r"cancel and", r"fix", r"waive", r"confirm", r"until", r"pending"):
        for s in sents:
            if re.search(r"\b" + verb, s, re.I):
                return s
    return None


def _clean_quote(text: str) -> str:
    """Customer text we quote: em dashes and look-alikes become a plain hyphen (no em dashes in any output)."""
    return tone.DASH_LOOKALIKES.sub("-", text.replace("\u2014", "-").replace("\u2013", "-"))


def dispute_tickets_block(tk: pd.DataFrame) -> str:
    parts = []
    for t in tk.itertuples():
        ask = _ask_sentence(_clean_quote(t.body))
        quote = "\n".join("> " + l for l in _clean_quote(t.body).strip().splitlines() if l.strip())
        part = (f"Ticket {t.ticket_id}, opened {fmt_date(t.created_date)}, status {t.status_asof}, "
                f"names {', '.join(t.invoice_ids_mentioned)}.\n"
                f"The complaint, in their words:\n{quote}\n"
                f"What needs correcting (their subject line and request):\n> {_clean_quote(t.subject)}")
        if ask:
            part += f"\n> {ask}"
        parts.append(part)
    return "\n\n".join(parts)


def tickets_line(tk: pd.DataFrame) -> str:
    if tk.empty:
        return "no support tickets since 1 July 2026."
    show = tk[(tk.status_asof == "open") | tk.names_invoice]
    n_all = len(tk)
    if show.empty:
        return f"{n_all} ticket(s) since 1 July 2026, none open and none about an invoice."
    bits = []
    for t in show.head(3).itertuples():
        tag = " NAMES " + ", ".join(t.invoice_ids_mentioned) if t.names_invoice else ""
        bits.append(f'{t.ticket_id} ({t.status_asof}, {t.category}{tag}): "{_clean_quote(t.subject)}"')
    return "; ".join(bits)


def history_line(r0) -> str:
    if pd.isna(r0.n_paid) or not r0.n_paid:
        return "no paid invoices on record yet."
    med = r0.median_days_late_noncard if not pd.isna(r0.median_days_late_noncard) else r0.median_days_late
    s = (f"customer since {r0.signup_date.year}, {int(r0.n_paid)} invoices paid, "
         f"{int(round(r0.pct_late))}% after the due date, typically {int(med)} days late")
    if not pd.isna(r0.last_payment_date):
        s += f"; last payment {fmt_date(r0.last_payment_date)}"
    return s + "."


# ---------------------------------------------------------------- main build

# D's own safety net, independent of B: invoices named in any ticket (dispute,
# whatever the ticket status) and customers with an escalation ticket. A customer
# draft touching either is never auto-send (tone rule R1).
D_SAFETY_SQL = """
WITH t AS (SELECT * FROM core.tickets(CAST($as_of AS DATE)))
SELECT 'dispute' AS kind, unnest(invoice_ids_mentioned) AS key FROM t
UNION
SELECT 'escalation', customer_id FROM t
WHERE regexp_matches(lower(subject || ' ' || body),
      'chargeback|regulator|consumer affairs|terminat|attorney|lawyer|small claims|legal action')
"""


def build(as_of=AS_OF_DEFAULT, con=None, ai_provider=None, decisions=None):
    """Return (drafts_df, internal_df, decision_source).

    ai_provider(facts, ids) -> str|None. Default: llm.personal_sentence, used only
    for templates where ai_eval showed AI wins (none today). An explicit provider
    (tests, ai_eval) is tried on every template; its output still has to pass
    the tone guard or the template is used.

    decisions: optional DataFrame to use instead of B's file (tests feed a
    wrong "send" for a top 50 or disputed invoice to prove D still stops it)."""
    as_of = dt.date.fromisoformat(str(as_of))
    own = con is None
    con = con or connect()
    ai_ok = ai_allowed_templates() if ai_provider is None else None
    ai_provider = ai_provider or llm.personal_sentence
    try:
        if decisions is not None:
            dec, source = decisions.copy(), "override"
        else:
            dec, source = load_decisions(con, as_of)
        safety = con.execute(D_SAFETY_SQL, {"as_of": as_of}).df()
        disputed_ids = set(safety[safety.kind == "dispute"].key)
        escalated_cids = set(safety[safety.kind == "escalation"].key)
        facts = con.execute(INVOICE_FACTS_SQL, {"as_of": as_of}).df()
        dec = dec.drop(columns=[c for c in ("customer_id",) if c in dec.columns])
        work = facts.merge(dec[["invoice_id", "outcome", "rule_id"] + (["stage"] if "stage" in dec else [])],
                           on="invoice_id", how="inner")
        work["template_id"] = [template_for(r) for r in work.to_dict("records")]
        draftable = work[work.outcome.isin(["send", "human_review"]) & work.template_id.notna()].copy()
        con.register("work", draftable)
        groups = con.execute(GROUP_SQL).df()
        cids = sorted(set(work.customer_id))
        tickets = con.execute(TICKETS_SQL, {"as_of": as_of, "cids": cids}).df() if cids else pd.DataFrame()

        drafts, internal = [], []
        for g in groups.itertuples():
            rows = draftable[(draftable.customer_id == g.customer_id) &
                             (draftable.template_id == g.template_id)].sort_values("due_date")
            r0 = rows.iloc[0]
            tpl = load_template(g.template_id)
            vals = base_values(rows, g, with_days=g.template_id != "courtesy", as_of=as_of)
            vals["retry_start"] = fmt_date(g.min_issue)
            vals["retry_end"] = fmt_date(g.max_retry_until) if not pd.isna(g.max_retry_until) else ""
            subject, body = render(tpl, vals)
            disputed = bool(rows.invoice_id.isin(disputed_ids).any())
            escalated = g.customer_id in escalated_cids
            worst = next((o for o in ("escalate", "hold") if (rows.outcome == o).any()), None)
            ctx = guard_ctx(rows, g, is_top50=bool(rows.is_top50.any()), is_disputed=disputed or escalated,
                            decision_outcome=worst)
            flags = tone.check(subject, body, ctx)
            content_flags = [f for f in flags if not f.rule.startswith("R1")]

            ai_used, ai_note = False, ""
            sentence = None if (ai_ok is not None and g.template_id not in ai_ok) else ai_provider({"first_name": r0.contact_first_name, "tenure_years": r0.tenure_years,
                                    "n_paid": r0.n_paid, "pct_late": r0.pct_late, "stage": g.template_id},
                                   list(rows.invoice_id))
            if sentence:
                ai_body = _insert_after_greeting(body, sentence)
                ai_flags = [f for f in tone.check(subject, ai_body, ctx) if not f.rule.startswith("R1")]
                if not ai_flags and not content_flags:
                    body, ai_used = ai_body, True
                else:
                    ai_note = "AI draft failed tone guard, template used: " + "; ".join(map(str, ai_flags))

            top50 = bool(rows.is_top50.any())
            stale_bank = bool(r0.contact_is_stale) and r0.payment_method != "card"
            reasons = []
            if top50:
                reasons.append("top 50 account: a person reads it first")
            if disputed:
                reasons.append("invoice named in a support ticket: check the dispute is resolved")
            if escalated:
                reasons.append("customer has an escalation ticket")
            if (rows.outcome == "human_review").any() and not top50:
                reasons.append("decision says human review")
            if content_flags:
                reasons.append("tone guard failed")
            if g.template_id == "day45":
                reasons.append("promises Dana's call: confirm she has the call brief")
            if stale_bank:
                reasons.append("check contact: a billing contact left the firm (bank transfer customer)")
            if r0.contact_status != "active":
                reasons.append("contact is not active")
            for r in rows.itertuples():
                drafts.append({
                    "as_of": as_of, "invoice_id": r.invoice_id, "template_id": g.template_id,
                    "to_name": r0.contact_name, "to_email": r0.contact_email,
                    "subject": subject, "body": body,
                    "tone_pass": not content_flags, "tone_flags": "; ".join(map(str, flags)),
                    "ai_used": ai_used, "ai_note": ai_note,
                    "auto_send": not flags and not reasons,
                    "is_disputed": disputed, "is_escalated_customer": escalated,
                    "customer_id": g.customer_id, "customer_name": r0.customer_name,
                    "group_invoice_ids": ", ".join(rows.invoice_id), "n_in_group": int(g.n_invoices),
                    "decision_outcome": r.outcome, "decision_rule": r.rule_id, "decision_source": source,
                    "contact_status": r0.contact_status, "is_top50": bool(r.is_top50),
                    "review_required": bool(reasons) or bool(flags), "review_reason": "; ".join(reasons),
                    "draft_hash": draft_hash(subject, body), "is_synthetic": bool(r.is_synthetic),
                })

            # account manager notice before finance contacts the account
            am_tpl = load_template("am_notice")
            am_vals = dict(vals, stage_label=STAGE_LABEL[g.template_id])
            s2, b2 = render(am_tpl, am_vals)
            ctx2 = guard_ctx(rows, g, audience="internal", expected_first_name=am_vals["am_first_name"])
            internal.append(_internal_row(as_of, "am_notice", r0.account_manager, None, s2, b2, ctx2, rows, source))

            # Dana: call brief (top 50 or day 45) and optional post-call email
            if top50 or g.template_id == "day45":
                tk = tickets[tickets.customer_id == g.customer_id] if len(tickets) else pd.DataFrame()
                why = (f"top 50 account (ARR rank {int(r0.arr_rank)}, {fmt_money(r0.arr_asof)} a year); "
                       f"nothing goes to them without a person, so a call comes first."
                       if top50 else
                       f"the day 45 email tells {r0.contact_first_name} you will call.")
                stale = parse_stale(r0.stale_contacts)
                bvals = dict(vals, why_line=why, history_line=history_line(r0),
                             tickets_line=tickets_line(tk),
                             stale_note=(" Do not ask for " + ", ".join(n for n, _ in stale) + ": left the firm.")
                             if stale else "")
                s3, b3 = render(load_template("call_brief"), bvals)
                ctx3 = guard_ctx(rows, g, audience="internal", expected_first_name="Dana",
                                 stale_contacts=[],  # the brief names them on purpose, as a warning
                                 extra_amounts=[r0.arr_asof] if top50 else [],
                                 extra_dates=[r0.last_payment_date] + list(tk.created_date if len(tk) else []),
                                 extra_days=[] if pd.isna(r0.median_days_late) else
                                 [r0.median_days_late, r0.median_days_late_noncard])
                internal.append(_internal_row(as_of, "call_brief", VP_FINANCE, None, s3, b3, ctx3, rows, source))
                pvals = dict(vals, sender_name=VP_FINANCE)
                s4, b4 = render(load_template("post_call"), pvals)
                ctx4 = guard_ctx(rows, g)
                internal.append(_internal_row(as_of, "post_call", r0.contact_name, r0.contact_email,
                                              s4, b4, ctx4, rows, source))

        # dispute notices: unpaid invoices named in a ticket, decision hold or escalate
        disp_ids = set(tickets.explode("invoice_ids_mentioned").invoice_ids_mentioned.dropna()) if len(tickets) else set()
        held = work[work.invoice_id.isin(disp_ids) & work.outcome.isin(["hold", "escalate"])].copy()
        if len(held):
            held["template_id"] = "dispute_notice"
            con.register("work", held)
            for g in con.execute(GROUP_SQL).df().itertuples():
                rows = held[held.customer_id == g.customer_id].sort_values("due_date")
                r0 = rows.iloc[0]
                tk = tickets[(tickets.customer_id == g.customer_id) &
                             tickets.invoice_ids_mentioned.apply(lambda l: bool(set(l) & set(rows.invoice_id)))]
                vals = base_values(rows, g, as_of=as_of)
                vals["tickets_block"] = dispute_tickets_block(tk)
                vals["ticket_ids"] = ", ".join(tk.ticket_id)
                s5, b5 = render(load_template("dispute_notice"), vals)
                ctx5 = guard_ctx(rows, g, audience="internal", expected_first_name="Marcus",
                                 stale_contacts=[], extra_dates=list(tk.created_date))
                row = _internal_row(as_of, "dispute_notice", AR_OWNER, None, s5, b5, ctx5, rows, source)
                row["cc_name"] = BILLING_SUPPORT
                internal.append(row)
    finally:
        if own:
            con.close()
    return pd.DataFrame(drafts), pd.DataFrame(internal), source


def _internal_row(as_of, tid, to_name, to_email, subject, body, ctx, rows, source):
    flags = tone.check(subject, body, ctx)
    return {"as_of": as_of, "template_id": tid, "customer_id": rows.iloc[0].customer_id,
            "customer_name": rows.iloc[0].customer_name, "invoice_ids": ", ".join(rows.invoice_id),
            "to_name": to_name, "to_email": to_email, "cc_name": None,
            "subject": subject, "body": body, "tone_pass": not flags,
            "tone_flags": "; ".join(map(str, flags)), "ai_used": False, "decision_source": source,
            "draft_hash": draft_hash(subject, body)}


GALLERY_PICK_SQL = """
-- one real unpaid invoice per customer template, to render every template even
-- when today's decisions do not call for it (render check only, not a decision)
SELECT * FROM (
  SELECT i.*, t.template_id,
    row_number() OVER (PARTITION BY t.template_id ORDER BY i.days_past_due DESC, i.invoice_id) AS rn
  FROM core.invoice_state(CAST($as_of AS DATE)) i
  JOIN (VALUES ('courtesy', 'noncard', -5, 0), ('day7', 'noncard', 7, 20), ('day21', 'noncard', 21, 44),
               ('day45', 'noncard', 45, 89), ('failed_card', 'card', 8, 119),
               ('payment_received', 'noncard', 1, 89), ('post_call', 'noncard', 1, 89),
               ('second_reminder', 'noncard', 21, 89))
       AS t(template_id, kind, lo, hi)
    ON i.days_past_due BETWEEN t.lo AND t.hi
   AND (CASE WHEN i.payment_method = 'card' THEN 'card' ELSE 'noncard' END) = t.kind
  WHERE i.is_unpaid_ledger
) WHERE rn = 1 ORDER BY template_id
"""


def gallery(as_of=AS_OF_DEFAULT, con=None) -> pd.DataFrame:
    """Render every customer template on a real record and run the tone guard."""
    own = con is None
    con = con or connect()
    try:
        picks = con.execute(GALLERY_PICK_SQL, {"as_of": str(as_of)}).df()
        out = []
        for _, p in picks.iterrows():
            rows = picks[picks.invoice_id == p.invoice_id].head(1)
            con.register("work", rows)
            g = next(con.execute(GROUP_SQL).df().itertuples())
            vals = base_values(rows, g, with_days=p.template_id not in ("courtesy", "payment_received"), as_of=as_of)
            vals["retry_start"] = fmt_date(g.min_issue)
            vals["retry_end"] = fmt_date(g.max_retry_until) if not pd.isna(g.max_retry_until) else ""
            if p.template_id == "post_call":
                vals["sender_name"] = VP_FINANCE
            s, b = render(load_template(p.template_id), vals)
            flags = tone.check(s, b, guard_ctx(rows, g))
            out.append({"template_id": p.template_id, "invoice_id": p.invoice_id, "to_email": p.contact_email,
                        "to_name": p.contact_name, "subject": s, "body": b, "tone_pass": not flags,
                        "tone_flags": "; ".join(map(str, flags))})
        return pd.DataFrame(out)
    finally:
        if own:
            con.close()


def write_preview(drafts: pd.DataFrame, internal: pd.DataFrame, path: Path, gal: pd.DataFrame | None = None) -> None:
    out = ["# Drafts preview (generated by drafting.py; one example per kind)", ""]
    if gal is not None and len(gal):
        out += ["# Part 1: every customer template rendered on a real record (render check, not a decision)", ""]
        for r in gal.itertuples():
            out += [f"## {r.template_id} ({r.invoice_id})", "", f"To: {r.to_email}  \nSubject: {r.subject}  \n"
                    f"Tone guard: {'pass' if r.tone_pass else 'FAIL ' + r.tone_flags}", "", "```", r.body.rstrip(), "```", ""]
        out += ["# Part 2: today's drafts, first of each kind", ""]
    for df, col in ((drafts, "template_id"), (internal, "template_id")):
        if df.empty:
            continue
        for tid, sub in df.groupby(col, sort=True):
            r = sub.iloc[0]
            to = r.to_email if isinstance(r.to_email, str) else r.to_name
            cc = f"  \nCc: {r.cc_name}" if "cc_name" in r and isinstance(r.cc_name, str) else ""
            out += [f"## {tid}", "", f"To: {to}{cc}  \nSubject: {r.subject}  \nTone guard: "
                    f"{'pass' if r.tone_pass else 'FAIL ' + r.tone_flags}", "", "```", r.body.rstrip(), "```", ""]
    path.write_text("\n".join(out))


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("--as-of", default=str(AS_OF_DEFAULT))
    a = ap.parse_args(argv)
    ok, why = llm.status()
    print(f"AI: {'on' if ok else 'off'} ({why})")
    drafts, internal, source = build(a.as_of)
    OUT.mkdir(parents=True, exist_ok=True)
    drafts.to_parquet(OUT / "drafts.parquet", index=False)
    internal.to_parquet(OUT / "internal_drafts.parquet", index=False)
    gal = gallery(a.as_of)
    write_preview(drafts, internal, OUT / "drafts_preview.md", gal)
    print("template render check:", ", ".join(f"{r.template_id}={'pass' if r.tone_pass else 'FAIL'}"
                                              for r in gal.itertuples()))
    con = duckdb.connect()
    print(f"decisions: {source}")
    print(con.execute(f"""SELECT template_id, count(*) AS invoices, count(DISTINCT customer_id) AS messages,
        sum(CASE WHEN NOT tone_pass THEN 1 ELSE 0 END) AS tone_fail,
        sum(CASE WHEN review_required THEN 1 ELSE 0 END) AS to_review, round(sum(0),0) AS _
        FROM read_parquet('{OUT / 'drafts.parquet'}') GROUP BY 1 ORDER BY 1""").df().drop(columns="_").to_string(index=False)
          if len(drafts) else "no customer drafts")
    print(con.execute(f"""SELECT template_id, count(*) AS docs,
        sum(CASE WHEN NOT tone_pass THEN 1 ELSE 0 END) AS tone_fail
        FROM read_parquet('{OUT / 'internal_drafts.parquet'}') GROUP BY 1 ORDER BY 1""").df().to_string(index=False)
          if len(internal) else "no internal drafts")


if __name__ == "__main__":
    main()
