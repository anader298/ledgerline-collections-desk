"""Workstream B: read support tickets for collections signals.

    import sys; sys.path.insert(0, "tool/collections")
    import ticket_signals
    sig = ticket_signals.ticket_signals("2026-10-31")    # one row per ticket (per named invoice)

Signals: dispute (customer contests a Ledgerline charge), escalation (legal,
regulator, chargeback, cancellation or termination: sla_policy.md routes these
to the Head of Support), payment_claim (customer says they paid), unrelated,
and unclassified (rules pass only, config rules_unclassified_review: the ticket
talks about our charges or privacy but the rules cannot tell if it questions
our bill; it goes to Marcus as a review item, never a send).
Most tickets that talk about "invoices" are about the customer's own client
invoices inside the product; those are unrelated.

Two readers, same output columns:
  1. rules: regex and keywords, always available (AI fully off).
  2. llm: a provider behind `TicketReader`. Live Claude when ANTHROPIC_API_KEY
     is set and LLM_PROVIDER_DPA_CONFIRMED=1; otherwise the build-time cache in
     tool/data/llm_cache/ticket_signals.jsonl (labels written by Claude reading
     every in-scope ticket on 2026-12-04).

Merge (safety first): a ticket is only treated as unrelated when the text
gives no reason to doubt it. The ticket category is never used (two of the 14
disputed invoices sit on tickets tagged How-to: INV-25712, INV-25834).
  - LLM label present: use it, except
      * the ticket names an INV-nnnnn id and the LLM says unrelated: rules win;
      * the LLM says unrelated but the rules found a hold-strength signal: the
        ticket goes to a person (confidence set inside the review band,
        method "conflict").
  - No LLM label: rules.
"""
from __future__ import annotations

import datetime as dt
import json
import os
import re
import sys
from pathlib import Path
from typing import Protocol

import pandas as pd

HERE = Path(__file__).resolve().parent
TOOL = HERE.parent
sys.path.insert(0, str(HERE))
import core_views  # noqa: E402

CACHE = TOOL / "data" / "llm_cache" / "ticket_signals.jsonl"
OUT = TOOL / "build" / "out"
AS_OF_DEFAULT = dt.date(2026, 10, 31)
SIGNALS = ("dispute", "escalation", "payment_claim", "unrelated", "unclassified")  # unclassified: rules fallback only
COLS = ["ticket_id", "customer_id", "invoice_id", "signal", "confidence", "evidence_quote", "method"]

# Tickets the build-time cache covers: every ticket of a customer that had an
# unpaid invoice at any point from 2026-07-01 to 2026-10-31 (700 tickets).
CACHE_SCOPE_SQL = """
WITH anyu AS (SELECT DISTINCT customer_id FROM raw.finance_invoices
              WHERE issue_date <= DATE '2026-10-31'
                AND (paid_date IS NULL OR paid_date >= DATE '2026-07-01'))
SELECT ticket_id FROM core.tickets('2026-10-31')
WHERE customer_id IN (SELECT customer_id FROM anyu)
"""

# ---------------------------------------------------------------- rules pass
INV_RE = re.compile(r"INV-\d{5}")
ESCALATION = [
    (r"chargeback|contest(ing)? the charge|dispute .{0,30}(card issuer|bank)|disputing charges with my bank", 0.85),
    (r"consumer affairs|regulator|ombudsman|professional body", 0.8),
    (r"letter before action|commence proceedings|counsel has been instructed|legal action|our solicitor|our lawyer|recovering costs from you|involve our insurers", 0.85),
    (r"terminat(e|ion) of services|discontinu(e|ing) ledgerline|formal notice|signed with another vendor|moving off ledgerline", 0.8),
    (r"cancel (the|our) (account|subscription)|close our account|do not renew|won't be needing .{0,60}subscription", 0.75),
]
WITHHOLD = r"won'?t (be )?pay|not paying|we are not paying|wont be paying|hold off paying|on hold|paused payment|payment (is )?on hold|not authori[sz]ing payment|unable to process payment|we'll settle once|settle once|until (it'?s|its) fixed|reissue|void it|we'll pay, not before|not before"
OUR_BILL = r"\b(charged|billed|charge|refund|credit(ed)?|prorat\w*|invoice|subscription|seat|plan)\b"
OWN_CLIENT = r"\bour clients?\b|\bclient'?s\b|\bthe client\b|\ba client\b|\bclients'"
PAYMENT_CLAIM = r"\bwe (already |have )?paid\b|paid (it|this) (twice|already)|paid .{0,40}as well|already paid|payment (was|has been) sent"
DOUBLE = r"charged (us )?twice|billed (us )?twice|two charges|second charge|duplicate (charge|refund)"
# Rules-only fallback (review B, 2026-12-04). A ticket the rules would call unrelated but that talks about
# money moving between the customer and Ledgerline (a charge, proration, credit, refund, a plan change) or
# about privacy/confidentiality is "unclassified": the rules cannot say whether it questions our bill, so
# it pauses the account until Marcus reads it (HOLD_TICKET_UNREAD, COO 2026-12-04), never a send. Off by config
# (rules_unclassified_review: false). Product words that look like money but are the customer's own
# invoicing are stripped first; any mention of the customer's own clients keeps the ticket unrelated.
UNCLASSIFIED_MONEY = (r"\b(charged?|charges|overcharg\w*|prorat\w*|partial (charge|month|amount)|credit(ed)?|refund\w*"
                      r"|plan price|plan change|pricing page|list price|downgrad\w*|upgrad\w* .{0,40}(charge|bill|invoice))\b"
                      r"|seats? .{0,40}\b(invoice|bill)\b")
UNCLASSIFIED_PRIVACY = (r"\bgdpr\b|data protection|deletion request|personal data|confidential\w*"
                        r"|something formal|legal entity|compliance officer|not authori[sz]ed to receive")
UNCLASSIFIED_STRIP = r"credit notes?|reverse charge"
UNCLASSIFIED_OWN = OWN_CLIENT + r"|\bclient\b|retainer"
UNCLASSIFIED_CONFIDENCE = 0.45  # inside the review band [review_min, hold_min): a person reads it


def rule_label(subject: str, body: str, ids: list[str] | None = None) -> dict:
    """Deterministic label for one ticket. Returns signal, invoice_id, confidence, quote."""
    text = f"{subject or ''} {body or ''}"
    low = text.lower()
    ids = list(ids) if ids is not None else sorted(set(INV_RE.findall(text)))

    def quote(pat):
        m = re.search(pat, text, flags=re.I)
        if not m:
            return text[:120]
        # the sentence that holds the match, verbatim
        start = max(text.rfind(".", 0, m.start()), text.rfind("?", 0, m.start()), text.rfind("!", 0, m.start())) + 1
        end_m = re.search(r"[.?!]", text[m.end():])
        end = m.end() + end_m.end() if end_m else len(text)
        return text[start:end].strip()

    for pat, conf in ESCALATION:
        if re.search(pat, low):
            own = re.search(OWN_CLIENT, low) and not re.search(r"\byou\b|\byour\b|ledgerline", low)
            return dict(signal="escalation", invoice_id=ids[0] if ids else None,
                        confidence=conf - (0.3 if own else 0.0), evidence_quote=quote(pat))
    if ids and re.search(WITHHOLD, low):
        return dict(signal="dispute", invoice_id=ids[0], confidence=0.9, evidence_quote=quote(WITHHOLD))
    if ids:  # a Ledgerline invoice id named in a ticket is never treated as unrelated
        return dict(signal="dispute", invoice_id=ids[0], confidence=0.75, evidence_quote=quote(INV_RE.pattern))
    if re.search(PAYMENT_CLAIM, low) and not re.search(OWN_CLIENT, low):
        return dict(signal="payment_claim", invoice_id=None, confidence=0.5, evidence_quote=quote(PAYMENT_CLAIM))
    if re.search(DOUBLE, low) and not re.search(OWN_CLIENT, low):
        return dict(signal="dispute", invoice_id=None, confidence=0.5, evidence_quote=quote(DOUBLE))
    if re.search(WITHHOLD, low) and re.search(OUR_BILL, low) and not re.search(OWN_CLIENT, low):
        return dict(signal="dispute", invoice_id=None, confidence=0.45, evidence_quote=quote(WITHHOLD))
    if re.search(UNCLASSIFIED_PRIVACY, low):
        return dict(signal="unclassified", invoice_id=None, confidence=UNCLASSIFIED_CONFIDENCE,
                    evidence_quote=quote(UNCLASSIFIED_PRIVACY))
    stripped = re.sub(UNCLASSIFIED_STRIP, " ", low)
    if re.search(UNCLASSIFIED_MONEY, stripped) and not re.search(UNCLASSIFIED_OWN, low):
        m = re.search(UNCLASSIFIED_MONEY, stripped)
        return dict(signal="unclassified", invoice_id=None, confidence=UNCLASSIFIED_CONFIDENCE,
                    evidence_quote=quote(re.escape(m.group(0))))
    return dict(signal="unrelated", invoice_id=None, confidence=0.6, evidence_quote=(body or subject or "")[:120])


def rule_signals(tickets: pd.DataFrame) -> pd.DataFrame:
    rows = []
    for r in tickets.itertuples():
        ids = list(r.invoice_ids_mentioned) if getattr(r, "invoice_ids_mentioned", None) is not None else None
        lab = rule_label(r.subject, r.body, ids)
        rows.append(dict(ticket_id=r.ticket_id, customer_id=r.customer_id, method="rule", **lab))
    return pd.DataFrame(rows, columns=COLS)


# ---------------------------------------------------------------- LLM readers
class TicketReader(Protocol):
    name: str

    def label(self, tickets: pd.DataFrame) -> pd.DataFrame:  # columns COLS (+ method_detail)
        ...


class CachedReader:
    """Labels produced at build time and stored in the repo. Runs with no key."""
    name = "llm_cached_build_time"

    def __init__(self, path: Path = CACHE):
        self.path = path

    def label(self, tickets: pd.DataFrame) -> pd.DataFrame:
        if not self.path.exists():
            return pd.DataFrame(columns=COLS + ["method_detail"])
        rows = [json.loads(l) for l in self.path.read_text().splitlines() if l.strip()]
        df = pd.DataFrame(rows)
        df = df[df.ticket_id.isin(tickets.ticket_id)].copy()
        df["method_detail"] = df["method"]
        df["method"] = "llm"
        return df[COLS + ["method_detail"]]


PROMPT = """You read a support ticket sent to Ledgerline (billing software for professional firms).
Classify it for the collections team, who must not chase a customer that disputes Ledgerline's own bill,
has escalated (legal action, regulator, chargeback, cancellation or termination), or says it already paid.
Most tickets about "invoices" concern the customer's own client invoices inside the product: those are "unrelated".
Return JSON only: {"signal": "dispute|escalation|payment_claim|unrelated", "invoice_id": "INV-nnnnn or null",
"confidence": 0..1, "evidence_quote": "<verbatim sentence from the ticket>"}.

Subject: {subject}
Body: {body}"""


class ClaudeReader:
    """Live Claude through the anthropic SDK.

    DPA REQUIREMENT: ticket text holds card fragments, bank details and the
    customer's own client lists (sla_policy.md). It may only go to a provider
    under a data processing agreement approved by legal that forbids training
    on the data. This reader refuses to run unless LLM_PROVIDER_DPA_CONFIRMED=1
    is set by whoever signed that agreement. Each call is logged (purpose and
    ticket id, never the text) to tool/build/llm_calls.jsonl.
    """
    name = "llm_live"

    def __init__(self, legal_cleared: bool = False):
        # legal_cleared: config ai_legal_cleared (Legal's written sign-off), passed by ai_reader.py
        # v2 (reviewer feedback on the data limit): BOTH conditions, always. Legal's sign-off is read from config
        # here, whatever the caller passes, and the DPA flag must be set too: no single switch lets ticket text out.
        import llm  # noqa: PLC0415
        if not llm.legal_cleared():
            raise RuntimeError("config ai_legal_cleared is not true: no ticket text leaves the machine")
        if os.environ.get("LLM_PROVIDER_DPA_CONFIRMED") != "1":
            raise RuntimeError("LLM_PROVIDER_DPA_CONFIRMED is not 1: no ticket text leaves the machine")
        import anthropic  # imported only when used; not needed with AI off
        self.client = anthropic.Anthropic()  # reads ANTHROPIC_API_KEY
        self.model = os.environ.get("LEDGERLINE_MODEL", "claude-sonnet-5-5")
        self.log = TOOL / "build" / "llm_calls.jsonl"

    def label(self, tickets: pd.DataFrame) -> pd.DataFrame:
        rows = []
        for r in tickets.itertuples():
            msg = self.client.messages.create(
                model=self.model, max_tokens=300,
                messages=[{"role": "user", "content": PROMPT.replace("{subject}", str(r.subject))
                           .replace("{body}", str(r.body))}])
            with self.log.open("a") as f:
                f.write(json.dumps({"ts": dt.datetime.now().isoformat(), "purpose": "ticket_signal",
                                    "record_ids": [r.ticket_id], "model": self.model}) + "\n")
            try:
                txt = msg.content[0].text
                out = json.loads(txt[txt.find("{"): txt.rfind("}") + 1])
            except Exception:
                continue  # rules cover this ticket
            if out.get("signal") not in SIGNALS:
                continue
            if out.get("evidence_quote") and out["evidence_quote"] not in f"{r.subject} {r.body}":
                out["confidence"] = min(float(out.get("confidence", 0.5)), 0.5)  # unverifiable quote: a person reads it
            rows.append(dict(ticket_id=r.ticket_id, customer_id=r.customer_id,
                             invoice_id=out.get("invoice_id") or None, signal=out["signal"],
                             confidence=float(out.get("confidence", 0.5)),
                             evidence_quote=out.get("evidence_quote", ""), method="llm",
                             method_detail="llm_live"))
        return pd.DataFrame(rows, columns=COLS + ["method_detail"])


RETRY_NOTE = ("Your previous answer failed a check: {reason}. Answer again in the same JSON format; the "
              "evidence_quote must be copied word for word from the ticket.")


def _claude_retry(self, ticket: dict, reason: str, previous: dict | None = None) -> dict | None:
    """ONE retry for a label that failed ai_reader.check: the same fixed PROMPT, the earlier failure reason passed
    back as a second turn. The prompt itself never changes (no learning during the shadow quarter)."""
    msg = self.client.messages.create(
        model=self.model, max_tokens=300,
        messages=[{"role": "user", "content": PROMPT.replace("{subject}", str(ticket.get("subject")))
                   .replace("{body}", str(ticket.get("body")))},
                  {"role": "assistant", "content": json.dumps(previous or {})},
                  {"role": "user", "content": RETRY_NOTE.replace("{reason}", str(reason))}])
    with self.log.open("a") as f:
        f.write(json.dumps({"ts": dt.datetime.now().isoformat(), "purpose": "ticket_signal_retry",
                            "record_ids": [ticket.get("ticket_id")], "model": self.model}) + "\n")
    try:
        txt = msg.content[0].text
        out = json.loads(txt[txt.find("{"): txt.rfind("}") + 1])
    except Exception:
        return None
    return out if out.get("signal") in SIGNALS else None


ClaudeReader.retry = _claude_retry


EVAL_MODE = "eval_cached"   # the only mode that merges Claude's labels into the signals: offline evaluation only


def pick_reader(mode: str = "rules") -> TicketReader | None:
    """Review I (B1): exactly one gate for AI in decisions, ai_reader (config ai_legal_cleared, then Dana's switch).
    Here only the evaluation's explicit EVAL_MODE reads Claude's SAVED labels (never a live call). Every other value
    (rules, auto, cached, live, the config default, any env var) reads by rules: config and env cannot turn it on."""
    if mode == EVAL_MODE:
        return CachedReader()
    return None


# ---------------------------------------------------------------- merge
def ticket_signals(as_of=AS_OF_DEFAULT, con=None, mode: str | None = None, cfg: dict | None = None) -> pd.DataFrame:
    """Final signal per ticket created on or before as_of, plus both readers' labels."""
    import engine  # config loader lives there
    cfg = cfg or engine.load_config()
    mode = mode if mode == EVAL_MODE else "rules"   # see pick_reader: config ticket_reader and env vars are ignored
    hold_min, review_min = cfg["hold_min_confidence"], cfg["review_min_confidence"]
    as_of = dt.date.fromisoformat(str(as_of))
    t = core_views.tickets(as_of, con)
    rules = rule_signals(t)
    if not cfg.get("rules_unclassified_review", False):  # fallback off: unclassified reads as unrelated, as before
        off = rules.signal == "unclassified"
        rules.loc[off, "signal"] = "unrelated"
        rules.loc[off, "confidence"] = 0.6
    reader = pick_reader(mode)
    llm = reader.label(t) if reader else pd.DataFrame(columns=COLS + ["method_detail"])
    m = t[["ticket_id", "customer_id", "created_at", "status_asof", "category", "subject"]].merge(
        rules.drop(columns=["customer_id", "method"]).add_prefix("rule_").rename(columns={"rule_ticket_id": "ticket_id"}),
        on="ticket_id", how="left").merge(
        llm.drop(columns=["customer_id", "method"]).add_prefix("llm_").rename(columns={"llm_ticket_id": "ticket_id"}),
        on="ticket_id", how="left")
    ids = {k: (list(v) if v is not None else []) for k, v in t.set_index("ticket_id").invoice_ids_mentioned.items()}

    out = []
    for r in m.itertuples():
        named = list(ids.get(r.ticket_id) or [])
        has_llm = isinstance(r.llm_signal, str)
        if not has_llm:
            src = "rule"
            sig, inv, conf, q, detail = r.rule_signal, r.rule_invoice_id, r.rule_confidence, r.rule_evidence_quote, "rule_regex"
        elif r.llm_signal == "unrelated" and named:
            src = "rule"
            sig, inv, conf, q, detail = r.rule_signal, r.rule_invoice_id, max(r.rule_confidence, hold_min), r.rule_evidence_quote, "rule_override_invoice_named"
        elif r.llm_signal == "unrelated" and r.rule_signal != "unrelated" and r.rule_confidence >= hold_min:
            src = "conflict"
            sig, inv, q, detail = r.rule_signal, r.rule_invoice_id, r.rule_evidence_quote, "llm_unrelated_rule_flagged"
            conf = round((review_min + hold_min) / 2, 2)
        else:
            src = "llm"
            sig, inv, conf, q, detail = r.llm_signal, r.llm_invoice_id, r.llm_confidence, r.llm_evidence_quote, r.llm_method_detail
        inv = inv if isinstance(inv, str) and inv else None
        if inv is None and named and sig in ("dispute", "escalation"):
            inv = named[0]
        out.append(dict(ticket_id=r.ticket_id, customer_id=r.customer_id, invoice_id=inv, signal=sig,
                        confidence=float(conf), evidence_quote=q, method=src, method_detail=detail,
                        created_at=r.created_at, status_asof=r.status_asof,
                        invoice_ids_mentioned=",".join(named),
                        rule_signal=r.rule_signal, rule_confidence=r.rule_confidence,
                        llm_signal=r.llm_signal if has_llm else None,
                        llm_confidence=r.llm_confidence if has_llm else None))
    df = pd.DataFrame(out)
    # one extra row per further invoice a dispute ticket names
    extra = []
    for r in df[df.signal == "dispute"].itertuples():
        for iv in (ids.get(r.ticket_id) or [])[1:]:
            e = r._asdict(); e.pop("Index"); e["invoice_id"] = iv; extra.append(e)
    if extra:
        df = pd.concat([df, pd.DataFrame(extra)], ignore_index=True)
    df["as_of"] = as_of
    df["reader"] = reader.name if reader else "rules_only"
    return df


def agreement(sig: pd.DataFrame, con=None) -> pd.DataFrame:
    """Rules vs LLM label counts, computed in DuckDB."""
    import duckdb
    c = duckdb.connect()
    c.register("s", sig[sig.llm_signal.notna()][["ticket_id", "rule_signal", "llm_signal"]])
    return c.execute("""
        SELECT llm_signal, rule_signal, count(*) AS n,
               sum(CASE WHEN llm_signal = rule_signal THEN 1 ELSE 0 END) AS agree
        FROM s GROUP BY ALL ORDER BY llm_signal, rule_signal""").df()


def main(argv=None):
    import argparse
    ap = argparse.ArgumentParser()
    ap.add_argument("--as-of", default=str(AS_OF_DEFAULT))
    ap.add_argument("--mode", default="rules", choices=["rules", EVAL_MODE])
    a = ap.parse_args(argv)
    sig = ticket_signals(a.as_of, mode=a.mode)
    OUT.mkdir(parents=True, exist_ok=True)
    sig.to_parquet(OUT / "ticket_signals.parquet", index=False)
    print(agreement(sig).to_string(index=False))


if __name__ == "__main__":
    main()
