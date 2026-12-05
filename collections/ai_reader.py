"""AI ticket reader as a switch: Claude's labels can only make the desk MORE careful.

    import ai_reader
    ai_reader.mode(cfg, stored)                      # "off" unless Legal cleared; then Dana's stored choice
    dec2 = ai_reader.overlay(dec, as_of, con, cfg, alog)   # engine.decide(ai_reader=True) calls this

One gate (review I, B1): this module is the only way AI reaches a decision. ticket_signals reads by rules for every
decision (config ticket_reader and env vars are ignored); engine.decide applies the overlay only when its caller
passes ai_reader=True, which the app does only in "Holds live". The evaluation never does.

Condition and owner (COO, 2026-12-04): Legal's written sign-off on the data agreement is the condition
(config `ai_legal_cleared`, default false); Dana owns the switch. Until Legal clears it the switch stays off
and cannot be turned on, by anyone. Then it has three states (Maya, 2026-12-04): Off; Shadow (the AI label and its
verbatim quote shown beside the rules decision, nothing changes); Holds live (the add-only holds below). The go-live
bar for Shadow to Holds live is written in config `ai_shadow_bar` before the shadow month starts. The switch state has
one store, state/ai_reader.json (queue_data.ai_mode reads it, queue_data.set_ai_mode writes it); every change is in
the action log with the person. If Legal's flag is withdrawn the stored choice is reset to Off, so a later sign-off
starts from Off and needs Dana again.

Labels: the build-time cache tool/data/llm_cache/ticket_signals.jsonl (Claude read every in-scope ticket;
`labeled_on` in each row). A live Claude call is made only when ANTHROPIC_API_KEY is set AND config
`ai_legal_cleared: true` AND Dana's switch is not Off (the caller passes allow_live), and only for tickets the cache
does not hold. The replay page never passes allow_live, so it never calls the model.

Safety rule (the rules keep the last word):
  * only an AI label in AI_HOLD_SIGNALS counts (a dispute, or a complaint: escalation or complaint);
  * a checker (rules) runs before any label reaches Marcus: the quote must appear verbatim in the ticket, and the
    ticket's account must match the customer (and any invoice the label names). A failed read gets ONE retry with
    the reason passed back; failing again it goes to Marcus as "AI read failed check" with no hold, and is logged
    (build/out/ai_reader_ignored.jsonl). The reader prompt stays fixed for the quarter (no learning in shadow);
    people's judgments go to state/ai_judgments.db and are never read by the reader;
  * only a live ticket counts (review I, M3): open, or solved within AI_SOLVED_DAYS (14) of the morning; and only an
    invoice past due or due within AI_DUE_WITHIN_DAYS (7). The hold dates from the first day both were true, so it
    sits in Marcus's lane (top 50 stays with Dana) with the one-click Release;
  * it can only change an invoice the rules would SEND or leave alone (no_action, never NO_ACTION_REPLACED).
    Every rules hold, escalation and review stands as it is. AI never releases, sends or removes anything.
  * a confident label (confidence >= hold_min_confidence) holds the customer's invoices (HOLD_AI_READER) until
    a person releases it (Marcus's one-click Release on the AI item, action ai_hold_released, or the Held screen); a softer one (review band) pauses the account until Marcus
    reads the ticket (HOLD_AI_READER_UNREAD), like a vague ticket under the rules.
Reason on every such row: "AI reader: <label>, quote: '<evidence>'".
"""
from __future__ import annotations

import datetime as dt
import json
import os
from pathlib import Path

import duckdb
import pandas as pd

AI_SOLVED_DAYS = 14       # a solved ticket counts for this many days after it was solved (review I, M3)
AI_DUE_WITHIN_DAYS = 7    # an invoice counts once it is due within this many days, or past due
HERE = Path(__file__).resolve().parent
TOOL = HERE.parent
CACHE = TOOL / "data" / "llm_cache" / "ticket_signals.jsonl"
IGNORED_LOG = TOOL / "build" / "out" / "ai_reader_ignored.jsonl"
AI_HOLD_SIGNALS = ("dispute", "escalation", "complaint")
RULE_HOLD, RULE_UNREAD = "HOLD_AI_READER", "HOLD_AI_READER_UNREAD"
AI_RULES = (RULE_HOLD, RULE_UNREAD)
# outcomes the AI may make more careful; everything else is the rules' last word
SOFTER = ("send", "no_action")
POLICY_SOURCE = "docs/collections_policy.md"
POLICY_QUOTE = ("Do not chase an invoice the customer has disputed, or a customer with an open support escalation, "
                "until the account manager says so.")
LABEL_COLS = ["ticket_id", "customer_id", "ai_signal", "ai_invoice_id", "ai_confidence", "ai_quote", "ai_source",
              "labeled_on"]


# ------------------------------------------------------------------ switch
def legal_cleared(cfg: dict) -> bool:
    """Legal's written sign-off on the data agreement (config ai_legal_cleared). Only a literal true counts."""
    return cfg.get("ai_legal_cleared") is True


MODES = ("off", "shadow", "live")
MODE_LABELS = {"off": "Off", "shadow": "Shadow", "live": "Holds live"}


def stored_mode(path: Path) -> str:
    """Dana's stored choice in the one store (state/ai_reader.json). Missing or unreadable: off (fail safe)."""
    if not path.exists():
        return "off"
    try:
        m = json.loads(path.read_text()).get("mode", "off")
    except Exception:
        return "off"
    return m if m in MODES else "off"


def mode(cfg: dict, path: Path) -> str:
    """off, shadow (AI label and quote shown beside the rules decision, nothing changes) or live (add-only holds).
    Off unless Legal cleared it, whatever is stored."""
    return stored_mode(path) if legal_cleared(cfg) else "off"


def shadow_bar(cfg: dict) -> dict:
    """The go-live bar, written in config before the shadow month starts (Maya, 2026-12-04). Read-only on screen."""
    return dict(cfg.get("ai_shadow_bar") or {})


# ------------------------------------------------------------------ labels
def cache_rows(path: Path = CACHE) -> pd.DataFrame:
    if not path.exists():
        return pd.DataFrame(columns=["ticket_id", "customer_id", "signal", "invoice_id", "confidence",
                                     "evidence_quote", "labeled_on"])
    return pd.DataFrame([json.loads(x) for x in path.read_text().splitlines() if x.strip()])


def cache_date(path: Path = CACHE) -> str | None:
    """The date the saved labels were written (labeled_on), via DuckDB."""
    c = cache_rows(path)
    if not len(c) or "labeled_on" not in c.columns:
        return None
    return duckdb.query_df(c, "c", "SELECT max(labeled_on) AS d FROM c").df().d.iloc[0]


def quote_ok(quote, subject, body) -> bool:
    """The evidence quote must appear verbatim in the ticket (subject or body)."""
    q = str(quote or "").strip()
    if not q:
        return False
    s, b = str(subject or ""), str(body or "")
    return q in b or q in s or q in f"{s} {b}" or q in f"{s}\n{b}"


def live_allowed(cfg: dict, allow_live: bool = False) -> bool:
    """A live API call needs an API key, Legal's sign-off in config AND a caller that passes allow_live (the app,
    only while Dana's switch is Shadow or Holds live). Nothing else turns it on."""
    return bool(allow_live) and bool(os.environ.get("ANTHROPIC_API_KEY")) and legal_cleared(cfg)


def _live_labels(tickets: pd.DataFrame) -> pd.DataFrame:
    import ticket_signals as ts  # noqa: PLC0415
    try:
        return ts.ClaudeReader(legal_cleared=True).label(tickets)  # only reached when live_allowed(cfg)
    except Exception as e:  # SDK missing or provider error: the cache and the rules cover it
        print(f"[ai_reader] live reader unavailable ({e}); cached labels only")
        return pd.DataFrame(columns=ts.COLS + ["method_detail"])


def _live_retry(ticket: dict, reason: str, previous: dict | None = None) -> dict | None:
    """The one retry: the same fixed prompt, plus the failure reason passed back. Live reader only."""
    import ticket_signals as ts  # noqa: PLC0415
    try:
        return ts.ClaudeReader(legal_cleared=True).retry(ticket, reason, previous)
    except Exception as e:
        print(f"[ai_reader] retry unavailable ({e})")
        return None


# ------------------------------------------------------------------ checker (Maya, 2026-12-04)
def check(label: dict, ticket: dict, invoice_owner: dict) -> str | None:
    """Rules check every AI label before it can reach Marcus. Returns the failure reason, or None if it passes:
    (a) the quoted words appear verbatim in the ticket;
    (b) the ticket's account matches the customer: the label's customer is the ticket's customer, and an invoice
        the label names belongs to that customer."""
    if not quote_ok(label.get("ai_quote"), ticket.get("subject"), ticket.get("body")):
        return "the quoted words do not appear verbatim in the ticket"
    tc, lc = ticket.get("customer_id"), label.get("customer_id")
    if lc is not None and not (isinstance(lc, float) and pd.isna(lc)) and str(lc) != str(tc):
        return f"the label's account {lc} is not the ticket's account {tc}"
    inv = label.get("ai_invoice_id")
    if isinstance(inv, str) and inv:
        owner = invoice_owner.get(inv)
        if owner is None:
            return f"the label names {inv}, which is not an invoice in the ledger"
        if str(owner) != str(tc):
            return f"the label names {inv}, which belongs to {owner}, not the ticket's account {tc}"
    return None


def _invoice_owner(con=None) -> dict:
    if con is None:
        return {}
    try:
        return dict(con.execute("SELECT invoice_id, customer_id FROM raw.finance_invoices").fetchall())
    except Exception:
        return {}


def labels(tickets: pd.DataFrame, cfg: dict, cache: Path = CACHE, log: Path | None = None, con=None,
           invoice_owner: dict | None = None, retry=None, allow_live: bool = False) -> pd.DataFrame:
    """Claude's label per ticket (saved labels; live only if live_allowed), each run through check().
    A failed read gets ONE retry with the failure reason passed back (`retry(ticket, reason) -> label dict`;
    default: the live reader when live_allowed, else no retry is possible). Failing again, it is kept with
    check_ok False: it never holds anything and goes to Marcus as "AI read failed check". Failures are logged
    once to build/out/ai_reader_ignored.jsonl. The reader prompt is fixed (ticket_signals.PROMPT); nothing a
    person judges is read here (state/ai_judgments.db is not an input)."""
    c = cache_rows(cache)
    c = c[c.ticket_id.isin(tickets.ticket_id)].copy() if len(c) else c
    c = pd.DataFrame({"ticket_id": c.get("ticket_id", pd.Series(dtype=str)),
                      "customer_id": c.get("customer_id", pd.Series(dtype=str)),
                      "ai_signal": c.get("signal", pd.Series(dtype=str)),
                      "ai_invoice_id": c.get("invoice_id", pd.Series(dtype=object)),
                      "ai_confidence": c.get("confidence", pd.Series(dtype=float)),
                      "ai_quote": c.get("evidence_quote", pd.Series(dtype=str)),
                      "ai_source": "saved labels",
                      "labeled_on": c.get("labeled_on", pd.Series(dtype=str))})
    live = live_allowed(cfg, allow_live)
    if live:
        todo = tickets[~tickets.ticket_id.isin(c.ticket_id)]
        if len(todo):
            lv = _live_labels(todo)
            if len(lv):
                c = pd.concat([c, pd.DataFrame({
                    "ticket_id": lv.ticket_id, "customer_id": lv.customer_id, "ai_signal": lv.signal,
                    "ai_invoice_id": lv.invoice_id, "ai_confidence": lv.confidence, "ai_quote": lv.evidence_quote,
                    "ai_source": "live", "labeled_on": str(dt.date.today())})], ignore_index=True)
    if retry is None and live:
        retry = _live_retry
    owners = invoice_owner if invoice_owner is not None else _invoice_owner(con)
    tcols = [c for c in ("ticket_id", "customer_id", "subject", "body", "created_at", "status_asof",
                         "resolved_at_asof") if c in tickets.columns]
    tk = {r["ticket_id"]: r for r in tickets[tcols].to_dict("records")}
    rows = []
    for lab in c.to_dict("records"):
        t = tk.get(lab["ticket_id"], {})
        why = check(lab, t, owners)
        lab.update(retried=False, check_ok=why is None, check_reason=why, first_reason=why)
        if why is not None and retry is not None and lab.get("ai_signal") in AI_HOLD_SIGNALS:
            prev = {"signal": lab.get("ai_signal"), "invoice_id": lab.get("ai_invoice_id"),
                    "confidence": lab.get("ai_confidence"), "evidence_quote": lab.get("ai_quote")}
            try:
                again = retry(t, why, prev)  # one retry: the earlier answer and the failure reason passed back
            except TypeError:
                again = retry(t, why)
            lab["retried"] = True
            if again:
                again = {"ai_signal": again.get("signal", again.get("ai_signal")),
                         "ai_invoice_id": again.get("invoice_id", again.get("ai_invoice_id")),
                         "ai_confidence": float(again.get("confidence", again.get("ai_confidence", 0.5)) or 0.5),
                         "ai_quote": again.get("evidence_quote", again.get("ai_quote")),
                         "customer_id": again.get("customer_id", t.get("customer_id"))}
                why2 = check(again, t, owners)
                if why2 is None:
                    lab.update(again, check_ok=True, check_reason=None, ai_source=str(lab["ai_source"]) + ", retry")
                else:
                    lab.update(check_reason=f"failed twice: {why}; then {why2}")
            else:
                lab.update(check_reason=f"failed: {why}; the retry gave no usable answer")
        elif why is not None:
            lab["check_reason"] = f"failed: {why}; no retry possible without the live reader"
        lab["created_at"] = t.get("created_at")
        lab["status_asof"] = t.get("status_asof")
        lab["resolved_at"] = t.get("resolved_at_asof")
        rows.append(lab)
    cols = list(c.columns) + ["retried", "check_ok", "check_reason", "first_reason", "created_at", "status_asof",
                              "resolved_at"]
    out = pd.DataFrame(rows, columns=cols)
    out["quote_ok"] = out.check_ok  # kept for callers: a label is usable only if it passed the checker
    bad = out[~out.check_ok.astype(bool) & out.ai_signal.isin(AI_HOLD_SIGNALS)]
    if len(bad):
        _log_ignored(bad, log or IGNORED_LOG)
    return out.reset_index(drop=True)


def _log_ignored(bad: pd.DataFrame, path: Path) -> None:
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        seen = set()
        if path.exists():
            seen = {json.loads(x).get("ticket_id") for x in path.read_text().splitlines() if x.strip()}
        with path.open("a") as f:
            for r in bad.itertuples():
                if r.ticket_id in seen:
                    continue
                f.write(json.dumps({"ts": dt.datetime.now().isoformat(timespec="seconds"), "ticket_id": r.ticket_id,
                                    "ai_signal": r.ai_signal, "why": r.check_reason,
                                    "quote": str(r.ai_quote)[:200]}) + "\n")
    except Exception as e:  # logging never blocks the morning run
        print(f"[ai_reader] could not log ignored labels ({e})")


# ------------------------------------------------------------------ overlay
OVERLAY_SQL = """
WITH p AS (SELECT CAST($as_of AS DATE) AS d,
                  CAST($as_of AS DATE) + to_hours(CAST($cutoff AS INTEGER)) AS cutoff),
reads AS (SELECT DISTINCT substr(item_key, 8) AS ticket_id FROM al
          WHERE action = 'ticket_read' AND item_key LIKE 'ticket:%' AND CAST(ts AS DATE) <= (SELECT d FROM p)),
-- Marcus's one-click Release on an AI-added hold (item aihold:<ticket>): that ticket no longer holds anything
airel AS (SELECT DISTINCT substr(item_key, 8) AS ticket_id FROM al
          WHERE action = 'ai_hold_released' AND item_key LIKE 'aihold:%' AND CAST(ts AS DATE) <= (SELECT d FROM p)),
rel AS (SELECT invoice_id, max(CAST(ts AS TIMESTAMP)) AS rel_ts FROM al
        WHERE action = 'hold_released' AND CAST(ts AS DATE) <= (SELECT d FROM p) GROUP BY 1),
lab AS (
  SELECT l.*, CAST(l.created_at AS TIMESTAMP) AS created_ts,
         l.ai_confidence >= CAST($hold_min AS DOUBLE) AS strong
  FROM l, p
  WHERE l.quote_ok AND list_contains($signals, l.ai_signal)
    -- a live ticket only: open, or solved within $solved_days days of this morning (review I, M3)
    AND (coalesce(l.status_asof, 'open') <> 'solved' OR l.resolved_at IS NULL
         OR CAST(l.resolved_at AS TIMESTAMP) >= p.d - to_days(CAST($solved_days AS INTEGER)))
    AND l.ai_confidence >= CAST($review_min AS DOUBLE)
    AND CAST(l.created_at AS TIMESTAMP) < p.cutoff
    AND l.ticket_id NOT IN (SELECT ticket_id FROM airel)
    -- a soft label pauses until read; once read, the person decided
    AND (l.ai_confidence >= CAST($hold_min AS DOUBLE) OR l.ticket_id NOT IN (SELECT ticket_id FROM reads))),
hit AS (
  SELECT d.invoice_id, l.ticket_id, l.ai_signal, l.ai_quote, l.strong, l.created_ts,
         -- the first day both the ticket and the invoice counted: the hold dates from then, not from an old ticket
         greatest(CAST(l.created_ts AS DATE),
                  CAST((SELECT p.d FROM p) - to_days(CAST(d.days_past_due AS INTEGER) + CAST($due_days AS INTEGER)) AS DATE)) AS from_d
  FROM d JOIN lab l ON l.customer_id = d.customer_id
  LEFT JOIN rel ON rel.invoice_id = d.invoice_id
  WHERE list_contains($softer, d.outcome) AND d.rule_id <> 'NO_ACTION_REPLACED'
    -- only an invoice past due or due within $due_days days
    AND d.days_past_due >= -CAST($due_days AS INTEGER)
    -- a person's release after the ticket ends it (the AI never releases; a person may)
    AND (rel.rel_ts IS NULL OR rel.rel_ts < l.created_ts))
SELECT invoice_id,
  bool_or(strong) AS strong,
  string_agg(DISTINCT ticket_id, ',' ORDER BY ticket_id) AS tickets,
  string_agg(DISTINCT ticket_id, ',' ORDER BY ticket_id) FILTER (WHERE NOT strong) AS unread_tickets,
  arg_min(ai_signal, created_ts) AS ai_label,
  arg_min(ai_quote, created_ts) AS ai_quote,
  arg_min(ticket_id, created_ts) AS first_ticket,
  max(from_d) AS since
FROM hit GROUP BY 1
"""


def flags(dec: pd.DataFrame, as_of, labs: pd.DataFrame, cfg: dict, alog: pd.DataFrame | None,
          at: str = "morning") -> pd.DataFrame:
    """Invoices the AI would make more careful today: one row per invoice (see OVERLAY_SQL)."""
    import engine  # noqa: PLC0415
    al = alog.copy() if alog is not None and len(alog) else pd.DataFrame(
        {"ts": pd.Series(dtype=str), "invoice_id": pd.Series(dtype=str), "action": pd.Series(dtype=str),
         "item_key": pd.Series(dtype=str)})
    for col in ("invoice_id", "action", "item_key"):
        if col not in al.columns:
            al[col] = None
    al = al[["ts", "invoice_id", "action", "item_key"]].astype(object)
    m = duckdb.connect()
    try:
        m.register("d", dec[["invoice_id", "customer_id", "outcome", "rule_id", "days_past_due"]])
        m.register("l", labs if len(labs) else pd.DataFrame(
            {"ticket_id": pd.Series(dtype=str), "customer_id": pd.Series(dtype=str),
             "ai_signal": pd.Series(dtype=str), "ai_confidence": pd.Series(dtype=float),
             "ai_quote": pd.Series(dtype=str), "created_at": pd.Series(dtype="datetime64[ns]"),
             "quote_ok": pd.Series(dtype=bool), "status_asof": pd.Series(dtype=str),
             "resolved_at": pd.Series(dtype="datetime64[ns]")}))
        m.register("al", al)
        return m.execute(OVERLAY_SQL, dict(
            as_of=dt.date.fromisoformat(str(as_of)), cutoff=engine.cutoff_hour(cfg, at),
            hold_min=cfg["hold_min_confidence"], review_min=cfg["review_min_confidence"],
            signals=list(AI_HOLD_SIGNALS), softer=list(SOFTER), solved_days=AI_SOLVED_DAYS,
            due_days=AI_DUE_WITHIN_DAYS)).df()
    finally:
        m.close()


def reason_text(label, quote, strong: bool, tickets: str) -> str:
    q = " ".join(str(quote or "").split())
    head = f"AI reader: {label}, quote: '{q}'."
    if strong:
        return (head + f" Held on the AI reader's reading of {tickets}; nothing goes to this account until a person "
                "releases the hold. The rules alone would not have held it.")
    return (head + f" Account paused until someone reads {tickets}. The rules alone would not have paused it.")


def overlay(dec: pd.DataFrame, as_of, con, cfg: dict, alog: pd.DataFrame | None, at: str = "morning",
            labs: pd.DataFrame | None = None, allow_live: bool = False) -> pd.DataFrame:
    """The decisions with the AI's extra care applied. Only rows the rules send or leave alone can change, and
    only towards a hold. Adds columns rules_rule_id, rules_outcome, ai_label, ai_quote (None where unchanged)."""
    import core_views  # noqa: PLC0415
    out = dec.copy()
    for col in ("rules_rule_id", "rules_outcome", "ai_label", "ai_quote", "unread_tickets"):
        if col not in out.columns:
            out[col] = None
    if not len(out):
        return out
    if labs is None:
        labs = labels(core_views.tickets(as_of, con), cfg, con=con, allow_live=allow_live)
    f = flags(out, as_of, labs, cfg, alog, at)
    if not len(f):
        return out
    p = cfg["people"]
    for r in f.itertuples():
        i = out.index[out.invoice_id == r.invoice_id][0]
        strong = bool(r.strong)
        out.at[i, "rules_rule_id"] = out.at[i, "rule_id"]
        out.at[i, "rules_outcome"] = out.at[i, "outcome"]
        out.at[i, "rules_matched"] = (RULE_HOLD if strong else RULE_UNREAD) + "," + str(out.at[i, "rules_matched"] or "")
        out.at[i, "outcome"] = "hold"
        out.at[i, "rule_id"] = RULE_HOLD if strong else RULE_UNREAD
        out.at[i, "reason"] = reason_text(r.ai_label, r.ai_quote, strong, r.tickets)
        out.at[i, "policy_quote"] = POLICY_QUOTE
        out.at[i, "policy_source"] = POLICY_SOURCE
        out.at[i, "decision_quote"] = None
        out.at[i, "decision_source"] = None
        out.at[i, "evidence_ids"] = r.tickets
        out.at[i, "owner"] = p["ar_owner"]
        out.at[i, "queue"] = "marcus"
        out.at[i, "release_condition"] = (
            "A person releases it on the Held screen (hold_released). The AI never releases anything." if strong else
            "Marcus marks the ticket read (ticket_read); to keep holding after reading, he holds with a reason.")
        out.at[i, "hold_since"] = r.since
        out.at[i, "notify_am"] = out.at[i, "account_manager"]
        out.at[i, "unread_tickets"] = None if strong else r.unread_tickets
        out.at[i, "ai_label"] = r.ai_label
        out.at[i, "ai_quote"] = r.ai_quote
    return out


# ------------------------------------------------------------------ effect (for the screen)
EFFECT_SQL = """
SELECT count(*) FILTER (WHERE a.rule_id = 'HOLD_AI_READER') AS extra_holds,
       count(*) FILTER (WHERE a.rule_id = 'HOLD_AI_READER_UNREAD') AS extra_pauses,
       count(*) FILTER (WHERE a.rule_id IN ('HOLD_AI_READER', 'HOLD_AI_READER_UNREAD')) AS extra_total,
       count(*) FILTER (WHERE r.outcome = 'send' AND a.outcome <> 'send') AS sends_stopped,
       count(DISTINCT a.customer_id) FILTER (WHERE a.rule_id IN ('HOLD_AI_READER', 'HOLD_AI_READER_UNREAD')) AS customers,
       coalesce(sum(a.amount) FILTER (WHERE a.rule_id IN ('HOLD_AI_READER', 'HOLD_AI_READER_UNREAD')), 0) AS amount,
       count(*) FILTER (WHERE r.outcome IN ('hold', 'escalate', 'human_review') AND a.outcome <> r.outcome) AS rules_care_removed
FROM r JOIN a USING (invoice_id)
"""


def effect(rules_dec: pd.DataFrame, ai_dec: pd.DataFrame) -> dict:
    """Extra holds and pauses the AI adds today against rules only (DuckDB). rules_care_removed must be 0."""
    m = duckdb.connect()
    try:
        m.register("r", rules_dec[["invoice_id", "outcome", "rule_id"]])
        m.register("a", ai_dec[["invoice_id", "outcome", "rule_id", "customer_id", "amount"]])
        return m.execute(EFFECT_SQL).df().iloc[0].to_dict()
    finally:
        m.close()
