"""Data for the daily queue UI (workstream E).

Loads, for one as_of date:
  * contract objects from workstream A (tool/build/collections.duckdb, read only)
  * B, C, D outputs from tool/build/out/*.parquet
and falls back for any output missing for that date. `Bundle.sources` says
where each object came from; the UI prints it.

Resolution order per object (decisions, match_candidates, ticket_signals, drafts):
  1. tool/build/out/<name>.parquet, rows where as_of equals the chosen date
     (ticket_signals has no as_of column: rows whose ticket exists by as_of)
  2. the owning module called live, if it exposes a function from LIVE_HOOKS
  3. queue_fixtures (SQL stand-ins, labelled "fixture" in the UI)

Hard rule: every count, sum, age and comparison shown in the UI is a DuckDB
query (function `sql` below runs SQL over in-memory frames). Python only
formats strings.

E owns tool/state/actions.db (SQLite): the action log and two settings,
`supervised` (default on: every send waits for a click) and `sending_paused`
(the global off switch).
"""
from __future__ import annotations

import datetime as dt
import hashlib
import importlib
import json
import os
import re
import sqlite3
import sys
from dataclasses import dataclass, field
from pathlib import Path

import duckdb
import pandas as pd

HERE = Path(__file__).resolve().parent
TOOL = HERE.parent
OUT = TOOL / "build" / "out"
STATE = TOOL / "state"
OUTBOX = TOOL / "outbox"
ACTIONS_DB = STATE / "actions.db"
if str(HERE) not in sys.path:
    sys.path.insert(0, str(HERE))

import core_views  # noqa: E402
import queue_fixtures as fx  # noqa: E402

AS_OF_DEFAULT = dt.date(2026, 10, 31)
MIN_DATE, MAX_DATE = dt.date(2026, 7, 1), dt.date(2026, 10, 31)
HOLD_TO_DANA_DAYS = 14
# AI switch for the whole UI. "off" (default, what run.sh sets): ticket reading by rules only, drafts from
# templates only, no model is called and no cached model label is used. "cached": use B, C, D build outputs
# as written (they may carry cached AI ticket labels). Live AI is never called from the UI.
AI_MODE = os.environ.get("COLLECTIONS_AI", "off")

# module, candidate function names (first found wins). Each must accept as_of.
LIVE_HOOKS = {
    "decisions": ("engine", ["decide", "decisions_for"]),
    "match_candidates": ("matching", ["match_candidates"]),
    "ticket_signals": ("ticket_signals", ["ticket_signals_for", "ticket_signals"]),
    "drafts": ("drafting", ["build", "drafts_for"]),  # drafting.build returns (drafts, internal, source)
}

# Minutes per item, stated assumptions (shown on the screen). Phone calls are
# 15 because the human review said 5 to 8 was not honest.
MINUTES = {"receipt": 3, "tone_fail": 4, "review": 3, "phone": 15, "send_click": 0.5, "am_ask": 1, "call": 10}


def sql(query: str, params=None, **frames) -> pd.DataFrame:
    con = duckdb.connect()
    try:
        for k, v in frames.items():
            con.register(k, v)
        return con.execute(query, params or []).df()
    finally:
        con.close()


@dataclass
class Bundle:
    as_of: dt.date
    inv: pd.DataFrame
    unpaid: pd.DataFrame
    receipts: pd.DataFrame
    tickets: pd.DataFrame
    pay_hist: pd.DataFrame
    decisions: pd.DataFrame
    match_candidates: pd.DataFrame
    ticket_signals: pd.DataFrame
    drafts: pd.DataFrame
    recon: pd.DataFrame
    build_meta: dict
    sources: dict = field(default_factory=dict)
    # AI ticket reader (ai_reader.py): off, shadow or live, and Claude's saved label per ticket beside the rules
    # label (empty when off)
    ai_mode: str = "off"
    ai_labels: pd.DataFrame = field(default_factory=pd.DataFrame)

    @property
    def uses_fixtures(self) -> list[str]:
        return [k for k, v in self.sources.items() if v.startswith("fixture")]


# ------------------------------------------------------------------ loading
def _norm(df: pd.DataFrame) -> pd.DataFrame:
    if "as_of" in df.columns:
        df["as_of"] = pd.to_datetime(df["as_of"]).dt.date
    if "evidence_ids" in df.columns:  # list, array or string -> "a,b"
        df["evidence_ids"] = df["evidence_ids"].map(
            lambda v: v if isinstance(v, str) else ("" if v is None or (isinstance(v, float) and pd.isna(v))
                                                    else ",".join(str(x) for x in list(v))))
    return df


def _from_parquet(name, as_of, tickets):
    p = OUT / f"{name}.parquet"
    if not p.exists():
        return None
    try:
        df = _norm(pd.read_parquet(p))
    except Exception as e:  # half-written file from a parallel run
        print(f"[queue_data] could not read {p.name}: {e}")
        return None
    if "as_of" in df.columns:
        df = df[df.as_of == as_of]
    elif "ticket_id" in df.columns:
        df = df[df.ticket_id.isin(tickets.ticket_id)]
    return df.reset_index(drop=True) if len(df) else None


def _from_live(name, as_of, kwargs=None):
    mod_name, fns = LIVE_HOOKS[name]
    if not (HERE / f"{mod_name}.py").exists():
        return None
    try:
        mod = importlib.import_module(mod_name)
    except Exception as e:
        print(f"[queue_data] import {mod_name} failed: {e}")
        return None
    for fn in fns:
        f = getattr(mod, fn, None)
        if not callable(f):
            continue
        try:
            df = f(as_of, **(kwargs or {})) if fn not in ("decisions_for", "drafts_for", "ticket_signals_for") else f(as_of)
        except Exception as e:
            print(f"[queue_data] {mod_name}.{fn}({as_of}) failed: {e}")
            continue
        if isinstance(df, tuple) and df and isinstance(df[0], pd.DataFrame):
            df = df[0]
        if isinstance(df, pd.DataFrame):
            df = _norm(df.copy())
            if "as_of" in df.columns and len(df):
                df = df[df.as_of == as_of]
            return df.reset_index(drop=True), f"{mod_name}.{fn}"
    return None


def _parquet_ok(name, df) -> bool:
    """Accept a build output only if no AI touched it (review I, B1: COLLECTIONS_AI no longer changes this; AI
    reaches a decision only through the AI ticket reader switch)."""
    if name == "ticket_signals":
        return "reader" not in df.columns or set(df.reader.dropna()) <= {"rules"}
    if name == "decisions":
        return "ticket_reader" not in df.columns or set(df.ticket_reader.dropna()) <= {"rules", "rules_only", "none"}
    if name == "drafts":
        return "ai_used" not in df.columns or not df.ai_used.astype(bool).any()
    return True


def _resolve(name, as_of, tickets, fixture_fn, kwargs=None, use_parquet=True):
    df = _from_parquet(name, as_of, tickets) if use_parquet else None
    if df is not None and _parquet_ok(name, df):
        return df, f"out/{name}.parquet"
    live = _from_live(name, as_of, kwargs)
    if live is not None:
        return live[0], f"live {live[1]}"
    if fixture_fn is None:
        return pd.DataFrame(columns=["as_of", "payment_id", "invoice_id", "score", "band", "reasons", "customer_id"]), "missing"
    return _norm(fixture_fn()), "fixture (interim stand-in)"


def load(as_of=AS_OF_DEFAULT) -> Bundle:
    as_of = dt.date.fromisoformat(str(as_of))
    con = core_views.connect()
    try:
        inv = core_views.invoice_state(as_of, con)
        rec = core_views.unapplied_receipts(as_of, con)
        tix = core_views.tickets(as_of, con)
        hist = core_views.customer_pay_history(as_of, con)
        recon = core_views.recon_results(con)
        try:
            meta = con.execute("SELECT * FROM core.build_meta").df().iloc[0].to_dict()
        except Exception:
            meta = {}
    finally:
        con.close()
    unpaid = sql("SELECT * FROM inv WHERE is_unpaid_ledger", inv=inv)
    src = {}
    mc, src["match_candidates"] = _resolve("match_candidates", as_of, tix, None)
    off = True   # review I (B1): always rules here; the AI switch below is the only AI route into decisions
    sig, src["ticket_signals"] = _resolve("ticket_signals", as_of, tix, lambda: fx.ticket_signals(as_of, inv, tix),
                                          {"mode": "rules"} if off else None)
    b_sig = sig if src["ticket_signals"].startswith(("out/", "live")) else None
    # decisions always come from B's engine live: they depend on the action log (holds, dismissals, reads,
    # releases, sends), which a build-time parquet cannot see
    aim = ai_mode()
    daily_expiry_check()   # labelled examples: the same check the 17:00 release and run.sh make
    dec, src["decisions"] = _resolve("decisions", as_of, tix, lambda: fx.decisions(as_of, inv, sig, mc, tix),
                                     dict(signals=b_sig, ticket_mode="rules", ai_reader=aim == "live",
                                          ai_live_calls=aim == "live"), use_parquet=False)
    dec_for_d = dec.copy()
    # B adds invoice facts to its rows; keep one copy of each fact (invoice_state's) so joins stay simple
    dup = [c for c in dec.columns if c in inv.columns and c not in ("invoice_id", "as_of", "is_synthetic")]
    dec = dec.drop(columns=dup)
    # drafts must follow the decisions shown, so D is called with them unless its file was built from the same ones
    same = src["decisions"].startswith("out/")
    drf, src["drafts"] = _resolve("drafts", as_of, tix, lambda: fx.drafts(as_of, inv, dec),
                                  {"decisions": dec_for_d}, use_parquet=same)
    if not src["drafts"].startswith("fixture"):
        # D drafts from its own reading of the decisions; fill any send or review it has no draft for
        fill = sql("""SELECT f.* FROM f WHERE f.invoice_id NOT IN (SELECT invoice_id FROM d)""",
                   f=fx.drafts(as_of, inv, dec), d=drf)
        if len(fill):
            drf = pd.concat([drf, fill], ignore_index=True)
            src["drafts"] += f" + {len(fill)} fixture fill"
    for df in (dec, mc, sig, drf):
        if "is_synthetic" not in df.columns:
            df["is_synthetic"] = False
    src["ai"] = "off (rules and templates only)" if off else "cached build outputs"
    for col in ("hold_since", "policy_source", "hold_owner"):
        if col not in dec.columns:
            dec[col] = None
    if aim != "off":
        src["ai_reader"] = f"{aim} (saved labels from {_ai().cache_date()})"
    return Bundle(as_of, inv, unpaid, rec, tix, hist, dec, mc, sig, drf, recon, meta, src, aim,
                  ai_label_table(as_of, tix, sig, allow_live=True) if aim != "off" else pd.DataFrame())


def _stat(p: Path) -> tuple:
    try:
        s = p.stat()
        return (str(p), s.st_mtime_ns, s.st_size)
    except OSError:
        return (str(p), None, None)


def load_key(as_of) -> tuple:
    """Everything load(as_of) reads that can change while the app runs, for the app's cache key. A change to any of
    them gives a new key, so a cached Bundle is never served after the state it was built from has changed.
      * the action log rows dated on or before as_of (the engine reads only those: engine.action_log), hashed by
        content, so an insert, an update or a delete (deleting a labelled example redacts rows) all change it;
        a click logged today leaves yesterday's key, and so yesterday's cached Bundle, alone
      * the build outputs in build/out, the payment plans file, the send switch file the engine reads, config.yaml,
        rules.yaml and the email templates (by modification time and size)
      * the AI reader mode (it changes the decisions)"""
    import engine  # noqa: PLC0415  (the engine's own log path: tests point it at a scratch log)
    d = dt.date.fromisoformat(str(as_of)[:10])
    h = hashlib.sha256()
    path = engine.ACTIONS_DB
    if path.exists():
        try:
            c = sqlite3.connect(f"file:{path}?mode=ro", uri=True)
            try:
                log = pd.read_sql_query("SELECT rowid AS seq, ts, invoice_id, action, user, note, item_key "
                                        "FROM action_log ORDER BY rowid", c)
            finally:
                c.close()
            log = log[pd.to_datetime(log.ts, errors="coerce").dt.date <= d]   # the engine's own filter
            h.update(pd.util.hash_pandas_object(log.astype(str), index=False).values.tobytes())
        except (sqlite3.Error, pd.errors.DatabaseError):
            h.update(b"unreadable")
    cfg = _cfg()
    files = [*sorted(OUT.glob("*.parquet")), HERE / "config.yaml", HERE / "rules.yaml",
             TOOL / cfg.get("payment_plans_file", "state/payment_plans.csv"),
             TOOL / cfg.get("send_switch_file", "state/send_switch.json"), *sorted((TOOL / "templates").glob("*"))]
    return (str(d), str(path), h.hexdigest(), ai_mode(), tuple(_stat(p) for p in files))


# ------------------------------------------------------------------ action log and settings
# ts is the as_of morning plus the wall-clock time, so the engine (which filters the log by
# the date in ts) sees replayed actions on the replayed day; logged_at is the real clock.
SCHEMA = ["""CREATE TABLE IF NOT EXISTS action_log (
    ts TEXT NOT NULL, as_of TEXT NOT NULL, item_key TEXT NOT NULL, invoice_id TEXT,
    action TEXT NOT NULL, user TEXT NOT NULL, note TEXT, draft_hash TEXT, logged_at TEXT, covering_for TEXT)""",
          "CREATE TABLE IF NOT EXISTS settings (key TEXT PRIMARY KEY, value TEXT)",
          # sends approved during the day, waiting for the release (config release_hour, 17:00)
          """CREATE TABLE IF NOT EXISTS pending_sends (
    as_of TEXT NOT NULL, invoice_id TEXT NOT NULL, item_key TEXT NOT NULL, action TEXT NOT NULL, user TEXT NOT NULL,
    to_name TEXT, to_email TEXT, subject TEXT, body TEXT, draft_hash TEXT, queued_at TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'queued', resolved_at TEXT, note TEXT, template_id TEXT, group_keys TEXT,
    customer_id TEXT, members TEXT, text_source TEXT, release_on TEXT,
    PRIMARY KEY (as_of, invoice_id))""",
          # each day's release that has run (not while sending was paused): a later approval goes to the next one
          "CREATE TABLE IF NOT EXISTS releases (as_of TEXT PRIMARY KEY, ran_at TEXT NOT NULL, user TEXT)"]


def _defaults() -> dict:
    """Start from B's config.yaml (send_mode, sends_enabled) when it exists."""
    d = {"supervised": "1", "sending_paused": "0"}
    try:
        import yaml_cache
        cfg = yaml_cache.load(HERE / "config.yaml") or {}
        if "send_mode" in cfg:
            d["supervised"] = "0" if str(cfg["send_mode"]) == "auto" else "1"
        if "sends_enabled" in cfg:
            d["sending_paused"] = "0" if cfg["sends_enabled"] else "1"
    except Exception:
        pass
    return d


def _db():
    STATE.mkdir(parents=True, exist_ok=True)
    c = sqlite3.connect(ACTIONS_DB, timeout=30)
    c.execute("PRAGMA busy_timeout = 30000")   # wait for a writer rather than fail (R4 B2)
    for s in SCHEMA:
        c.execute(s)
    cols = [r[1] for r in c.execute("PRAGMA table_info(action_log)")]
    if "logged_at" not in cols:
        c.execute("ALTER TABLE action_log ADD COLUMN logged_at TEXT")
    if "covering_for" not in cols:
        c.execute("ALTER TABLE action_log ADD COLUMN covering_for TEXT")
    pcols = [r[1] for r in c.execute("PRAGMA table_info(pending_sends)")]
    # review G: one email per customer group, template kept for the recheck; then one queued email per group for
    # clicks too (customer_id, members: who approved each invoice and how, text_source: draft, edit or template)
    # review H: release_on, the release day of a row approved after that day's release ran or after its group's
    # email already went that day (the next working day); NULL means as_of
    for col in ("template_id", "group_keys", "customer_id", "members", "text_source", "release_on"):
        if col not in pcols:
            c.execute(f"ALTER TABLE pending_sends ADD COLUMN {col} TEXT")
    return c


def setting(key) -> bool:
    with _db() as c:
        r = c.execute("SELECT value FROM settings WHERE key = ?", (key,)).fetchone()
    return (r[0] if r else _defaults()[key]) == "1"


def set_setting(key, on: bool, user, as_of):
    """Supervised mode is Dana's (checked here, not only by the disabled toggle). Turning it back on cancels any
    automatic send queued under the desk-wide mode that is not on a graduated template."""
    if key == "supervised" and not is_dana(user):
        raise ValueError("only Dana switches supervised mode")
    with _db() as c:
        c.execute("INSERT OR REPLACE INTO settings VALUES (?, ?)", (key, "1" if on else "0"))
    if key == "sending_paused":  # B's engine reads this file (config send_switch_file) and holds every send
        (STATE / "send_switch.json").write_text(json.dumps({"sends_enabled": not on, "by": user,
                                                            "at": dt.datetime.now().isoformat(timespec="seconds")}))
    log_action(as_of, f"setting:{key}", f"{key}_{'on' if on else 'off'}", user)
    if key == "supervised" and on:
        cancel_auto(as_of, user, "supervised mode is back on")


def log_action(as_of, item_key, action, user, invoice_id=None, note=None, draft_hash=None):
    """Every action records who did it (user, required). A backup user's action also records whom he covered for."""
    if not str(user or "").strip():
        raise ValueError("every action records who did it: user is required")
    user = str(user).strip()
    bk = backup_of(user)
    with _db() as c:
        now = dt.datetime.now()
        c.execute("""INSERT INTO action_log (ts, as_of, item_key, invoice_id, action, user, note, draft_hash, logged_at,
                     covering_for) VALUES (?,?,?,?,?,?,?,?,?,?)""",
                  (f"{as_of}T{now:%H:%M:%S}", str(as_of), item_key, invoice_id, action, user, note,
                   draft_hash, now.isoformat(timespec="seconds"), bk["covers"] if bk else None))


# ------------------------------------------------------------------ users: Marcus, his backup, Dana
def _cfg() -> dict:
    try:
        import yaml_cache  # noqa: PLC0415
        return yaml_cache.load(HERE / "config.yaml") or {}
    except Exception:
        return {}


def backups() -> list[dict]:
    """config backup_users: [{name, role, covers}] (COO 2026-12-04: Ravi Quill, FP&A Analyst, covers Marcus Bell)."""
    return [dict(b) for b in (_cfg().get("backup_users") or []) if b.get("name") and b.get("covers")]


def _same_person(a, b) -> bool:
    a, b = str(a or "").strip().lower(), str(b or "").strip().lower()
    return bool(a) and bool(b) and (a == b or a == b.split()[0])


def backup_of(user) -> dict | None:
    """The backup entry when user is a backup (full or first name, any case), else None."""
    return next((b for b in backups() if _same_person(user, b["name"])), None)


def known_users() -> list[str]:
    """The sidebar's user switch: Marcus, his backups, Dana."""
    p = _cfg().get("people") or {}
    ar, vp = p.get("ar_owner", "Marcus Bell"), p.get("vp_finance", "Dana Ruiz")
    return [ar] + [b["name"] for b in backups() if b["name"] not in (ar, vp)] + [vp]


def acting_as(user) -> str:
    """Whose view rules apply: a backup gets the view of the person he covers for."""
    bk = backup_of(user)
    return bk["covers"] if bk else str(user or "").strip()


def vp_finance() -> str:
    return str((_cfg().get("people") or {}).get("vp_finance") or "Dana Ruiz")


def is_dana(user) -> bool:
    """The one check for Dana-only actions (supervised mode, auto-send approval and switch-back, plan approval, top 50
    view): the signed-in user, or whom a backup covers for, is config people.vp_finance (full or first name, any case).
    "Danaher Smith" is not Dana. Honor system for typed names, as elsewhere."""
    return _same_person(acting_as(user), vp_finance())


def covering_banner(user) -> str | None:
    bk = backup_of(user)
    if not bk:
        return None
    first = bk["covers"].split()[0]
    return (f"{bk['name']} ({bk['role']}) is covering for {first}. Same view as {first}: "
            f"his queue, no top 50 accounts. Every action is logged as {bk['name']}.")


def sees_top50(user, unpaid: pd.DataFrame) -> bool:
    """Top 50 accounts are Dana's (and their account managers'). Marcus and anyone covering for him never see them."""
    if backup_of(user):
        return False
    if is_dana(user):
        return True
    u = acting_as(user)
    return bool(len(sql("SELECT 1 FROM u WHERE lower(account_manager) = lower(?) LIMIT 1", [u], u=unpaid)))


def never_eligible_reason(template_id) -> str | None:
    import graduation  # noqa: PLC0415
    return graduation.never_reason(template_id)


def graduation_cap() -> float:
    import graduation  # noqa: PLC0415
    return graduation.max_send_amount(_cfg())


def switch_owner() -> str:
    """Who owns the off switch (anyone can use it). config send_switch_owner, default the VP Finance."""
    c = _cfg()
    return str(c.get("send_switch_owner") or (c.get("people") or {}).get("vp_finance") or "Dana Ruiz")


# ------------------------------------------------------------------ AI ticket reader switch (Dana's, after Legal)
AI_SETTING = "ai_reader_mode"
AI_WAITS = "waits for Legal's written sign-off"


def _ai():
    import ai_reader  # noqa: PLC0415
    return ai_reader


def ai_legal_cleared() -> bool:
    return _ai().legal_cleared(_cfg())


def ai_switch_file() -> Path:
    """The one store of Dana's AI choice (review I, M2): state/ai_reader.json. Nothing else holds it."""
    return STATE / "ai_reader.json"


def ai_mode() -> str:
    """off (default), shadow or live. Always off while config ai_legal_cleared is not true, whatever was saved; a
    choice saved before the flag was withdrawn is reset to Off (logged), so a later sign-off starts from Off."""
    f = ai_switch_file()
    if not ai_legal_cleared():
        if _ai().stored_mode(f) != "off":
            old = _ai().stored_mode(f)
            f.write_text(json.dumps({"mode": "off", "by": "system (Legal sign-off not in config)",
                                     "at": dt.datetime.now().isoformat(timespec="seconds")}))
            log_action(dt.date.today(), "setting:ai_reader", "ai_reader_off", "system (Legal sign-off not in config)",
                       note=f"AI ticket reader: {old} -> off (Legal's sign-off is not on file)")
        return "off"
    return _ai().mode({"ai_legal_cleared": True}, f)


def require_vp_finance(user, what: str) -> str:
    """Server-side role check for Dana-only changes (review I, M1). The user must be config people.vp_finance by
    full name (any case, spaces trimmed): not a first name, not a backup covering for someone. NOT authentication:
    this demo has no login, the name comes from the identity selector, so the check stops mistakes, not an
    impostor. A real deployment would put the desk behind the company's sign-in."""
    u = " ".join(str(user or "").split()).lower()
    if not u or u != vp_finance().lower() or backup_of(user):
        raise ValueError(f"only {vp_finance()} (VP Finance) {what}")
    return vp_finance()


def set_ai_mode(mode: str, user, as_of) -> None:
    """Dana's switch: Off, Shadow or Holds live. Checked here, not only by the greyed-out control: nobody can change
    it before Legal's written sign-off (config ai_legal_cleared), and then only the VP Finance (require_vp_finance).
    Saved in the one store (ai_switch_file) and logged with the real user."""
    mode = str(mode)
    if mode not in _ai().MODES:
        raise ValueError(f"unknown AI reader mode {mode}")
    if not ai_legal_cleared():
        raise ValueError(f"the AI ticket reader {AI_WAITS}")
    who = require_vp_finance(user, "switches the AI ticket reader")
    old = ai_mode()
    STATE.mkdir(parents=True, exist_ok=True)
    ai_switch_file().write_text(json.dumps({"mode": mode, "by": who,
                                            "at": dt.datetime.now().isoformat(timespec="seconds")}))
    log_action(as_of, "setting:ai_reader", f"ai_reader_{mode}", who, note=f"AI ticket reader: {old} -> {mode}")


def ai_label_table(as_of, tix: pd.DataFrame, sig: pd.DataFrame, allow_live: bool = False) -> pd.DataFrame:
    """One row per ticket: the rules label beside Claude's saved label and its quote (quote_ok: found verbatim)."""
    con = core_views.connect()
    try:
        labs = _ai().labels(tix, _cfg(), con=con, allow_live=allow_live and ai_mode() != "off")
    finally:
        con.close()
    have = "rule_signal" in sig.columns
    rules = pd.DataFrame({"ticket_id": sig.ticket_id,
                          "rule_signal": sig.rule_signal if have else sig.signal,
                          "rule_confidence": sig.rule_confidence if have else sig.confidence,
                          "rule_evidence_quote": sig.evidence_quote}).drop_duplicates("ticket_id")
    return sql("""SELECT l.ticket_id, l.customer_id, t.customer_name, l.created_at, r.rule_signal, r.rule_confidence,
                         l.ai_signal, l.ai_confidence, l.ai_quote, l.quote_ok, l.ai_source, l.labeled_on,
                         l.check_ok, l.check_reason, l.retried
                  FROM l LEFT JOIN r USING (ticket_id) LEFT JOIN t USING (ticket_id)
                  ORDER BY l.created_at""", l=labs, r=rules, t=tix[["ticket_id", "customer_name"]])


def ai_hold_items(b: "Bundle", lane: str = "marcus") -> pd.DataFrame:
    """AI-added holds (rules HOLD_AI_READER, HOLD_AI_READER_UNREAD), one item per ticket, with the quoted words, so
    Marcus can release a false alarm in one click without opening the ticket. lane: marcus (every account outside
    the top 50, however old the hold) or dana (top 50, as before)."""
    dec = b.decisions
    if "ai_quote" not in dec.columns or not len(dec):
        return pd.DataFrame(columns=["item_key", "ticket_id", "customer_name", "invoices", "amount", "ai_label",
                                     "ai_quote", "rule_id", "days_past_due", "invoice_id"])
    want = "NOT" if lane == "marcus" else ""
    return sql(f"""
      SELECT 'aihold:' || trim(t.ticket_id) AS item_key, trim(t.ticket_id) AS ticket_id,
             any_value(u.customer_name) AS customer_name,
             string_agg(DISTINCT d.invoice_id, ', ' ORDER BY d.invoice_id) AS invoices, sum(u.amount) AS amount,
             any_value(d.ai_label) AS ai_label, any_value(d.ai_quote) AS ai_quote, any_value(d.rule_id) AS rule_id,
             max(u.days_past_due) AS days_past_due, min(d.invoice_id) AS invoice_id
      FROM dec d JOIN unpaid u USING (invoice_id), unnest(string_split(d.evidence_ids, ',')) t(ticket_id)
      WHERE d.rule_id IN ('HOLD_AI_READER', 'HOLD_AI_READER_UNREAD')
        AND {want} coalesce(u.is_top50, false)
        AND 'aihold:' || trim(t.ticket_id) NOT IN (SELECT item_key FROM clr)
      GROUP BY 1, 2 ORDER BY amount DESC""",
               dec=dec.assign(hold_escalated_to_vp=dec.get("hold_escalated_to_vp", False)), unpaid=b.unpaid,
               clr=cleared(b.as_of))


def release_ai_hold(as_of, ticket_id, user, invoice_id=None, quote=None) -> None:
    """One click: Marcus (or Dana) releases an AI-added hold as a false alarm. Only the AI's hold for this ticket
    ends; the rules never read this action, so it cannot release anything the rules held. The call is recorded as a
    labelled example (false alarm)."""
    log_action(as_of, f"aihold:{ticket_id}", "ai_hold_released", user, invoice_id,
               "AI-added hold released by a person: the quote is not a complaint")
    record_judgment(ticket_id, quote, False, user)


def keep_ai_hold(as_of, ticket_id, user, invoice_id=None, quote=None) -> None:
    """Marcus confirms an AI-added hold is a real complaint: the hold stays (a person releases it later on the Held
    screen) and the call is recorded as a labelled example."""
    log_action(as_of, f"aihold:{ticket_id}", "ai_hold_confirmed", user, invoice_id, "real complaint: hold kept")
    record_judgment(ticket_id, quote, True, user)


def ai_check_failures(b: "Bundle") -> pd.DataFrame:
    """AI reads that failed the checker twice (or once, with no retry possible): Marcus sees "AI read failed
    check", with no hold. Only labels that would have mattered (a dispute or complaint)."""
    lab = b.ai_labels
    # Shadow changes nothing, Marcus's queue included (review I): these items exist only in Holds live
    if getattr(b, "ai_mode", "off") != "live" or not len(lab) or "check_ok" not in lab.columns:
        return pd.DataFrame(columns=["item_key", "ticket_id", "customer_name", "ai_signal", "check_reason"])
    return sql("""SELECT 'aicheck:' || l.ticket_id AS item_key, l.ticket_id, l.customer_name, l.ai_signal,
                         l.check_reason
                  FROM l WHERE NOT l.check_ok AND list_contains($sig, l.ai_signal)
                    AND CAST(l.created_at AS TIMESTAMP) < CAST($d AS DATE) + to_hours(CAST($h AS INTEGER))
                    AND 'aicheck:' || l.ticket_id NOT IN (SELECT item_key FROM clr)
                  ORDER BY l.ticket_id""",
               dict(sig=list(_ai().AI_HOLD_SIGNALS), d=b.as_of, h=int(_cfg().get("morning_cutoff_hour", 8))),
               l=lab, clr=cleared(b.as_of))


# ------------------------------------------------------------------ labelled examples (state/ai_judgments.db)
# Maya, 2026-12-04: only ticket_id, the quoted sentence, the call, who and when. Never the whole ticket. Never read
# by the reader (ai_reader.py does not open this file); used only after the go-live decision, under Legal's sign-off.
JUDGMENTS_SCHEMA = """CREATE TABLE IF NOT EXISTS ai_judgments (
    ticket_id TEXT NOT NULL, quote TEXT, call TEXT NOT NULL, judged_by TEXT NOT NULL, judged_at TEXT NOT NULL)"""
JUDGMENT_COLS = ["ticket_id", "quote", "call", "judged_by", "judged_at"]


def judgments_db() -> Path:
    return STATE / "ai_judgments.db"


def _jdb():
    STATE.mkdir(parents=True, exist_ok=True)
    c = sqlite3.connect(judgments_db())
    c.execute(JUDGMENTS_SCHEMA)
    return c


def record_judgment(ticket_id, quote, real: bool, user, judged_at: str | None = None) -> None:
    """One labelled example. A quote longer than one sentence is cut to its first sentence; nothing else of the
    ticket is stored."""
    if not str(user or "").strip():
        raise ValueError("every judgment records who made it")
    q = " ".join(str(quote or "").split())
    m = re.match(r"(.+?[.?!])(\s|$)", q)
    q = (m.group(1) if m else q)[:300]
    with _jdb() as c:
        c.execute("INSERT INTO ai_judgments VALUES (?, ?, ?, ?, ?)",
                  (str(ticket_id), q, "real complaint" if real else "false alarm", str(user).strip(),
                   judged_at or dt.datetime.now().isoformat(timespec="seconds")))


def judgments() -> pd.DataFrame:
    with _jdb() as c:
        return pd.read_sql("SELECT rowid AS example_id, * FROM ai_judgments ORDER BY judged_at", c)


def retention_days() -> int:
    return int(_cfg().get("ai_example_retention_days", 365))


def _scrub_judgment(ticket_id) -> None:
    """Remove a deleted example's judgment from every other store (review I, M8), once no example for that ticket
    is left: the shadow judgment rows (pure records) are deleted; on ai_hold_released and ai_hold_confirmed the
    person and note are removed (the row stays, so a released AI hold stays released and the item stays cleared);
    the ticket's lines leave the ignored-labels log (build/out/ai_reader_ignored.jsonl)."""
    t = str(ticket_id)
    with _jdb() as c:
        if c.execute("SELECT count(*) FROM ai_judgments WHERE ticket_id = ?", (t,)).fetchone()[0]:
            return
    with _db() as c:
        c.execute("DELETE FROM action_log WHERE action = 'ai_shadow_judged' AND item_key = ?", (f"aishadow:{t}",))
        c.execute("""UPDATE action_log SET user = 'redacted (example deleted)', note = NULL, covering_for = NULL
                     WHERE action IN ('ai_hold_released', 'ai_hold_confirmed') AND item_key = ?""", (f"aihold:{t}",))
    log = _ai().IGNORED_LOG
    if log.exists():
        keep = [x for x in log.read_text().splitlines() if x.strip() and json.loads(x).get("ticket_id") != t]
        log.write_text("".join(k + "\n" for k in keep))


def purge_judgments(as_of=None, export_ticket_ids=None, now: dt.datetime | None = None) -> int:
    """The daily expiry check: delete an example older than ai_example_retention_days (by the real clock) or whose
    ticket is no longer in the tickets export, whichever comes first, and scrub its judgment everywhere else
    (_scrub_judgment). Each deletion is logged on the real date, by example number only (no ticket id, no quote)."""
    if not judgments_db().exists():
        return 0
    if export_ticket_ids is None:
        con = core_views.connect()
        try:
            export_ticket_ids = [r[0] for r in con.execute("SELECT ticket_id FROM raw.support_tickets").fetchall()]
        finally:
            con.close()
    now = now or dt.datetime.now()
    j = judgments()
    gone = sql("""SELECT example_id, ticket_id,
                         CASE WHEN CAST(judged_at AS TIMESTAMP) < CAST(? AS TIMESTAMP) - to_days(CAST(? AS INTEGER))
                              THEN 'older than ' || CAST(? AS INTEGER) || ' days'
                              ELSE 'ticket no longer in the tickets export' END AS why
                  FROM j WHERE CAST(judged_at AS TIMESTAMP) < CAST(? AS TIMESTAMP) - to_days(CAST(? AS INTEGER))
                     OR ticket_id NOT IN (SELECT ticket_id FROM e)""",
               [now, retention_days(), retention_days(), now, retention_days()], j=j,
               e=pd.DataFrame({"ticket_id": pd.Series(list(export_ticket_ids), dtype=object)}))
    for r in gone.itertuples():
        with _jdb() as c:
            c.execute("DELETE FROM ai_judgments WHERE rowid = ?", (int(r.example_id),))
        _scrub_judgment(r.ticket_id)
        log_action(now.date(), f"aiexample:{r.example_id}", "ai_example_deleted", "system (daily expiry check)", None,
                   f"example {r.example_id} deleted: {r.why}")
    return len(gone)


def daily_expiry_check() -> int:
    """Run by every daily entry point: the morning load, the 17:00 release (release.py) and run.sh. Never blocks
    the run; a failure is printed and logged."""
    try:
        return purge_judgments()
    except Exception as e:
        print(f"[queue_data] labelled-example expiry check failed: {e}")
        try:
            log_action(dt.date.today(), "aiexample:check", "ai_example_check_failed", "system (daily expiry check)",
                       None, str(e)[:200])
        except Exception:
            pass
        return 0


def delete_judgment(as_of, example_id, user) -> None:
    """Dana only (require_vp_finance): delete one labelled example and scrub its judgment everywhere. Logged with
    her name, by example number only."""
    who = require_vp_finance(user, "deletes a labelled example")
    with _jdb() as c:
        r = c.execute("SELECT ticket_id FROM ai_judgments WHERE rowid = ?", (int(example_id),)).fetchone()
        if not r:
            raise ValueError(f"no example {example_id}")
        c.execute("DELETE FROM ai_judgments WHERE rowid = ?", (int(example_id),))
    _scrub_judgment(r[0])
    log_action(dt.date.today(), f"aiexample:{example_id}", "ai_example_deleted", who, None,
               f"example {example_id} deleted by hand")


def judge_shadow(as_of, ticket_id, user, real: bool, invoice_id=None, quote=None) -> None:
    """Shadow month: Marcus judges what the AI would have held (Dana checks). Changes no decision. The call is
    recorded as a labelled example."""
    log_action(as_of, f"aishadow:{ticket_id}", "ai_shadow_judged", user, invoice_id,
               "real complaint" if real else "false alarm")
    record_judgment(ticket_id, quote, real, user)


def shadow_status(as_of) -> dict:
    """The shadow period (config ai_shadow_days, 90) and Marcus's judgements so far, against the written bar.
    All counts are a DuckDB query over the action log."""
    c = _cfg()
    bar = _ai().shadow_bar(c)
    a = actions()
    r = sql("""
      WITH s AS (SELECT max(CAST(as_of AS DATE)) AS started FROM a WHERE action = 'ai_reader_shadow'),
      j AS (SELECT item_key, arg_max(note, seq) AS verdict FROM a
            WHERE action = 'ai_shadow_judged' AND CAST(as_of AS DATE) >= (SELECT started FROM s)
              AND CAST(as_of AS DATE) <= CAST(? AS DATE) GROUP BY 1)
      SELECT (SELECT started FROM s) AS started,
             (SELECT started FROM s) + CAST(? AS INTEGER) AS ends,
             count(*) FILTER (WHERE verdict = 'real complaint') AS real_catches,
             count(*) FILTER (WHERE verdict = 'false alarm') AS false_alarms,
             CAST(? AS INTEGER) AS min_real, CAST(? AS DOUBLE) AS max_false_per_real,
             count(*) FILTER (WHERE verdict = 'real complaint') >= CAST(? AS INTEGER)
               AND count(*) FILTER (WHERE verdict = 'false alarm')
                   <= CAST(? AS DOUBLE) * count(*) FILTER (WHERE verdict = 'real complaint') AS bar_met_so_far
      FROM j""", [str(as_of), int(c.get("ai_shadow_days", 90)), int(bar.get("min_real_catches_rules_missed", 1)),
                  float(bar.get("max_false_alarms_per_real_catch", 10)), int(bar.get("min_real_catches_rules_missed", 1)),
                  float(bar.get("max_false_alarms_per_real_catch", 10))],
            a=a if len(a) else pd.DataFrame({"seq": pd.Series(dtype=int), "as_of": pd.Series(dtype=str),
                                             "action": pd.Series(dtype=str), "item_key": pd.Series(dtype=str),
                                             "note": pd.Series(dtype=str)}))
    out = r.iloc[0].to_dict()
    out["days"] = int(c.get("ai_shadow_days", 90))
    out["bar"] = bar
    return out


def ai_effect(as_of, assume_read: bool = False) -> dict:
    """What Holds live would add on this morning against rules only, from two engine runs on the same inputs
    (the rules' ticket labels and today's action log). Counts are a DuckDB query (ai_reader.effect).
    assume_read: also mark every ticket created before this morning as read (the evaluation's assumption: Marcus
    reads each vague ticket the next working morning). Under the rules alone an unread vague ticket already pauses
    its account, so the AI adds holds mainly after a person has read the ticket and let reminders resume."""
    import engine  # noqa: PLC0415
    import ticket_signals as ts  # noqa: PLC0415
    as_of = dt.date.fromisoformat(str(as_of))
    cfg = engine.load_config()
    con = core_views.connect()
    try:
        sig = ts.ticket_signals(as_of, con, mode="rules", cfg=cfg)
        alog = engine.action_log(as_of, ACTIONS_DB)
        if assume_read:
            t = sql("SELECT ticket_id FROM t WHERE CAST(created_at AS DATE) < CAST(? AS DATE)", [as_of],
                    t=core_views.tickets(as_of, con))
            alog = pd.concat([alog, pd.DataFrame({"ts": f"{as_of - dt.timedelta(days=1)}T09:00:00", "invoice_id": None,
                                                  "action": "ticket_read", "user": "assumed (replay)", "note": None,
                                                  "item_key": "ticket:" + t.ticket_id})], ignore_index=True)
        rules = engine.decide(as_of, con, cfg, signals=sig, alog=alog, ai_reader=False)
        ai = engine.decide(as_of, con, cfg, signals=sig, alog=alog, ai_reader=True)
    finally:
        con.close()
    added = sql("""SELECT a.invoice_id, a.customer_name, a.amount, r.outcome AS rules_outcome, r.rule_id AS rules_rule,
                          a.rule_id AS ai_rule, a.ai_label, a.ai_quote, a.evidence_ids AS tickets, a.queue
                   FROM a JOIN r USING (invoice_id) WHERE a.rule_id IN ('HOLD_AI_READER', 'HOLD_AI_READER_UNREAD')
                   ORDER BY a.amount DESC""", a=ai, r=rules)
    eff = {k: (int(v) if k != "amount" else float(v)) for k, v in _ai().effect(rules, ai).items()}
    return {"effect": eff, "added": added}


def renewals_tab_visible(user) -> bool:
    """Renewals (pilot): held back from account managers until collections runs cleanly (COO, 2026-12-04). Dana's
    view only (never Marcus or his backup), behind config renewals_tab_enabled (default true). Same role check as
    the AI switch (require_vp_finance); not authentication."""
    if not _cfg().get("renewals_tab_enabled", True):
        return False
    try:
        require_vp_finance(user, "sees the renewals pilot")
    except ValueError:
        return False
    return True


def actions() -> pd.DataFrame:
    """The action log; seq is the insert order (two actions can share a ts to the second)."""
    with _db() as c:
        return pd.read_sql("SELECT rowid AS seq, * FROM action_log ORDER BY ts, rowid", c)


CLEARING = ("approved", "edited_and_approved", "sent_on_click", "batch_approved", "handed_over", "match_confirmed",
            "match_rejected", "call_logged", "hold_released", "am_still_disputed", "done", "skipped",
            "review_held", "review_dismissed", "ticket_read", "account_held", "plan_miss_reviewed", "plan_ended",
            "invoice_replaced", "queued_for_release", "dropped_at_release", "plan_approved",
            "ai_hold_released", "ai_hold_confirmed", "ai_check_noted", "ai_shadow_judged")
HOLD_DISMISS = ("review_held", "review_dismissed")
PLAN_REASON = "payment plan"


def hold_or_dismiss(as_of, item_key, invoice_id, action, user, reason) -> None:
    """Marcus holds or dismisses a review item, with a reason. B's engine reads both from the log:
    review_held -> HOLD_BY_PERSON until a hold_released; review_dismissed -> the reminder stage due today
    is handled without a send (NO_ACTION_DISMISSED), or for a call item, the call is handled."""
    if action not in HOLD_DISMISS:
        raise ValueError(f"unknown action {action}")
    if not (reason or "").strip():
        raise ValueError("a reason is required")
    if not invoice_id:
        raise ValueError("an invoice is required")
    log_action(as_of, item_key, action, user, invoice_id, reason.strip())


def _plan_people() -> list[str]:
    try:
        import yaml_cache
        cfg = yaml_cache.load(HERE / "config.yaml") or {}
        return list(cfg.get("plan_people") or ["Marcus Bell", "Dana Ruiz"])
    except Exception:
        return ["Marcus Bell", "Dana Ruiz"]


def may_hold_account(user) -> bool:
    """Marcus or Dana (config plan_people), or a backup covering for one of them: full name or first name, any
    case. Honor system, as elsewhere."""
    return any(_same_person(acting_as(user), p) for p in _plan_people())


def hold_account(as_of, customer_id, user, reason=PLAN_REASON, invoice_id=None) -> None:
    """One click: the whole account is held (B's rule HOLD_PAYMENT_PLAN) until someone releases it. Every reminder
    and call to the customer stops. Logged as account_held, item_key account:<customer_id>."""
    if not may_hold_account(user):
        raise ValueError(f"only {' or '.join(_plan_people())} can put an account on hold")
    if not str(customer_id or "").strip():
        raise ValueError("a customer is required")
    if not (reason or "").strip():
        raise ValueError("a reason is required")
    log_action(as_of, f"account:{customer_id}", "account_held", user, invoice_id, reason.strip())


def release_account(as_of, customer_id, user, note=None) -> None:
    """Ends an account hold and any imported plan for the customer; reminders resume on the next run."""
    if not str(user or "").strip():
        raise ValueError("say who released it")
    log_action(as_of, f"account:{customer_id}", "account_released", user, None, note)
    log_action(as_of, f"plan:{customer_id}", "plan_ended", user, None, note or "released on the Held screen")


def review_plan_miss(as_of, item_key, user, keep: bool, reason) -> None:
    """Marcus reviews a missed instalment (item_key plan:<customer_id>:<due date>). keep=True: the plan stays and
    the account stays held. keep=False: the plan ends and normal reminders resume. Never a send."""
    if not (reason or "").strip():
        raise ValueError("a reason is required")
    parts = str(item_key).split(":")
    if len(parts) != 3 or parts[0] != "plan":
        raise ValueError(f"not a plan item: {item_key}")
    log_action(as_of, item_key, "plan_miss_reviewed", user, None, reason.strip())
    if not keep:
        log_action(as_of, f"plan:{parts[1]}", "plan_ended", user, None, reason.strip())


def mark_replaced(b, old_id, new_id, user, note=None) -> None:
    """Marcus marks an invoice "replaced by INV-x". B's engine stops reminders on the old invoice
    (NO_ACTION_REPLACED), moves its holds to the new one, and the new one's clock runs from its own due date."""
    old_id, new_id = str(old_id or "").strip().upper(), str(new_id or "").strip().upper()
    if not old_id or not new_id:
        raise ValueError("both invoices are required")
    if old_id == new_id:
        raise ValueError("an invoice cannot replace itself")
    if not str(user or "").strip():
        raise ValueError("say who marked it")
    chk = sql("""SELECT (SELECT count(*) FROM i WHERE invoice_id = ? AND is_unpaid_ledger) AS old_open,
                        (SELECT count(*) FROM i WHERE invoice_id = ?) AS new_exists,
                        (SELECT count(*) FROM i a JOIN i b ON a.customer_id = b.customer_id
                         WHERE a.invoice_id = ? AND b.invoice_id = ?) AS same_customer""",
              [old_id, new_id, old_id, new_id], i=b.inv).iloc[0]
    if not chk.old_open:
        raise ValueError(f"{old_id} is not an unpaid invoice on {b.as_of}")
    if not chk.new_exists:
        raise ValueError(f"{new_id} is not in the ledger on {b.as_of}")
    if not chk.same_customer:
        raise ValueError(f"{new_id} belongs to a different customer")
    log_action(b.as_of, f"replace:{old_id}:{new_id}", "invoice_replaced", user, old_id,
               (note or "").strip() or f"replaced by {new_id}")


def mark_ticket_read(as_of, ticket_ids, user, invoice_id=None) -> None:
    """Marcus has read a vague ticket: the account it paused (HOLD_TICKET_UNREAD) is released for that ticket."""
    for t in [x.strip() for x in str(ticket_ids).split(",") if x.strip()]:
        log_action(as_of, f"ticket:{t}", "ticket_read", user, invoice_id, None)


def cleared(as_of) -> pd.DataFrame:
    """item_keys closed by an action on or before as_of, or snoozed past as_of. An auto send cancelled after it was
    queued (auto_cancelled: the template went back to supervised, or its email could not go) is open again until
    the next clearing action: it waits for a click."""
    return sql(f"""SELECT item_key FROM a WHERE as_of <= ?
                   GROUP BY item_key
                   HAVING max(seq) FILTER (WHERE action IN {CLEARING} OR (action = 'snooze' AND ? < substr(note, 1, 10)))
                          > coalesce(max(seq) FILTER (WHERE action = 'auto_cancelled'), -1)""",
               [str(as_of), str(as_of)], a=actions())


def draft_hash(subject: str, body: str) -> str:
    return hashlib.sha256(f"{subject}\n\n{body}".encode()).hexdigest()[:12]


# ------------------------------------------------------------------ outbox
def ar_inbox() -> str:
    """The shared AR inbox every customer email names as Reply-To (Maya: signer = desk owner, replies to a shared
    inbox, so a reply reaches whoever runs the desk). Config ar_inbox."""
    return str(_cfg().get("ar_inbox") or "ar@ledgerline.example")


def write_eml(as_of, invoice_id, to_name, to_email, subject, body, kind="sent", approved_by=None) -> Path:
    """approved_by: who approved each invoice in the email (review H, finding 7), one header line."""
    if setting("sending_paused"):
        raise RuntimeError("Sending is paused.")
    d = OUTBOX / str(as_of)
    d.mkdir(parents=True, exist_ok=True)
    p = d / f"{invoice_id}.eml"
    who = f"X-Collections-Approved-By: {approved_by}\n" if approved_by else ""
    p.write_text(
        f"From: Ledgerline Finance <finance@ledgerline.example>\nTo: {to_name} <{to_email}>\n"
        f"Reply-To: Ledgerline Accounts Receivable <{ar_inbox()}>\n"
        f"Subject: {subject}\nDate: {as_of}\nX-Collections-Desk: {kind}\n{who}"
        f"MIME-Version: 1.0\nContent-Type: text/plain; charset=utf-8\n\n{body}\n")
    return p


# ------------------------------------------------------------------ send queue and the 17:00 release
def release_hour() -> int:
    try:
        import yaml_cache
        return int((yaml_cache.load(HERE / "config.yaml") or {}).get("release_hour", 17))
    except Exception:
        return 17


def release_label() -> str:
    return f"{release_hour():02d}:00"


def next_working_day(as_of) -> dt.date:
    """The next working day after as_of (Monday to Friday, not in config desk_holidays): the next release a late
    approval waits for (R4 B1b: a send queued for a holiday was never released)."""
    import desk_calendar  # noqa: PLC0415
    return desk_calendar.next_working_day(as_of, _cfg())


def day_label(d) -> str:
    d = dt.date.fromisoformat(str(d)[:10])
    return f"{d:%a} {d.day} {d:%b}"


def release_ran(as_of) -> bool:
    """True once the release for as_of has run (cron or button, sending on). An approval after that is queued for
    the next working day's release, never for a release that will not run again (review H, finding 4)."""
    with _db() as c:
        return c.execute("SELECT 1 FROM releases WHERE as_of = ?", (str(as_of),)).fetchone() is not None


def release_day(r) -> str:
    rel = r.get("release_on") if isinstance(r, dict) else getattr(r, "release_on", None)
    a = r.get("as_of") if isinstance(r, dict) else getattr(r, "as_of", None)
    return str(rel) if isinstance(rel, str) and rel.strip() else str(a)


def release_text(as_of, release_on) -> str:
    """'17:00 release' for today, '17:00 release on Mon 2 Nov' for a later day."""
    return f"{release_label()} release" + ("" if str(release_on) == str(as_of) else f" on {day_label(release_on)}")


def approvers(r) -> str:
    """Everyone who approved an invoice in this email, in order: 'Marcus Bell' or 'Ravi Quill and Marcus Bell'."""
    names = list(dict.fromkeys(str(m.get("user") or "").strip() for m in _members(r).values()
                               if str(m.get("user") or "").strip()))
    if len(names) < 2:
        return "".join(names)
    return ", ".join(names[:-1]) + " and " + names[-1]


def approvals_header(r, member_keys=None) -> str:
    """For the .eml: each invoice with its approver and approval kind."""
    m = _members(r)
    keys = [k for k in m if member_keys is None or k in set(member_keys)]
    return "; ".join(f"{k.split(':')[1]} {m[k].get('action')} by {m[k].get('user')}" for k in keys)


def queue_send(as_of, invoice_id, item_key, action, user, to_name, to_email, subject, body,
               template_id=None, group_keys=None) -> dict:
    """A click (or auto mode) approves a send; it is NOT sent now. It waits in pending_sends for the release
    (config release_hour, 17:00), which re-checks it against the day's receipts first. `action` is the kind of
    approval (sent_on_click, edited_and_approved, approved, batch_approved, auto_sent) and is what the release logs
    when the message goes. Logged now as queued_for_release.
    group_keys (auto sends): the item keys of every invoice the one email names (review G: one email per customer
    group). One pending row, one .eml; every invoice in it is logged, so each leaves Marcus's list and the revert
    check sees each one as chased.
    A reminder approved by a person (a Send click, a review approval, a batch approval) goes through queue_click:
    one queued email per customer group (customer, template) per release, naming only the invoices approved today."""
    if setting("sending_paused"):
        raise RuntimeError("Sending is paused.")
    if action not in SEND_ACTIONS:
        raise ValueError(f"unknown send action {action}")
    if group_keys is None and action != "auto_sent" and str(item_key).startswith("dec:"):
        return queue_click(as_of, invoice_id, item_key, action, user, to_name, to_email, subject, body, template_id)
    keys = [k.strip() for k in str(group_keys or item_key).split(",") if k.strip()]
    if item_key not in keys:
        keys = [item_key] + keys
    h = draft_hash(subject, body)
    # review H, finding 4: once today's release has run, an approval waits for the next working day's release
    rel, why = (str(next_working_day(as_of)), f"today's {release_label()} release has already run") \
        if release_ran(as_of) else (str(as_of), None)
    with _db() as c:
        c.execute("""INSERT OR REPLACE INTO pending_sends (as_of, invoice_id, item_key, action, user, to_name, to_email,
                     subject, body, draft_hash, queued_at, status, template_id, group_keys, release_on)
                     VALUES (?,?,?,?,?,?,?,?,?,?,?, 'queued', ?, ?, ?)""",
                  (str(as_of), invoice_id, item_key, action, user, to_name, to_email, subject, body, h,
                   dt.datetime.now().isoformat(timespec="seconds"), template_id, ",".join(keys), rel))
    when = release_text(as_of, rel) + (f" ({why})" if why else "")
    log_action(as_of, item_key, "queued_for_release", user, invoice_id, f"{action}, to {to_email}, queued for {when}", h)
    for k in keys:
        if k != item_key:
            log_action(as_of, k, "queued_for_release", user, k.split(":")[1],
                       f"{action}, to {to_email}, in one email with {invoice_id}, queued for {when}", h)
    return {"lead": invoice_id, "invoice_ids": [k.split(":")[1] for k in keys], "text_source": "draft",
            "replaced_edit": False, "already_queued": False, "release_on": rel, "why_later": why}


# ------------------------------------------------------------------ one queued email per customer group (clicks)
# The morning draft for a customer group (customer, template) names every invoice of the group. A person approves
# invoice by invoice (Send, a review approval, a batch approval, a Send after a hold is released), so the queued
# email is kept per group, not per click: the first approval queues it, each later approval in the same group the
# same day joins that one queued email (never a second copy), and its text always names exactly the invoices
# approved so far. An invoice that was skipped, held or never approved is not in it.
def _key_ids(keys) -> list[str]:
    return [k.split(":")[1] for k in keys]


def _row_keys(r) -> list[str]:
    g = r.get("group_keys") if isinstance(r, dict) else getattr(r, "group_keys", None)
    k0 = r.get("item_key") if isinstance(r, dict) else getattr(r, "item_key", None)
    return [k.strip() for k in str(g or k0 or "").split(",") if k.strip()]


def _members(r) -> dict:
    """{item_key: {"action", "user"}} for a queued email; older rows (one approval) fall back to the row's own."""
    raw = r.get("members") if isinstance(r, dict) else getattr(r, "members", None)
    try:
        m = json.loads(raw) if isinstance(raw, str) and raw.strip() else {}
    except ValueError:
        m = {}
    act = r.get("action") if isinstance(r, dict) else getattr(r, "action", None)
    usr = r.get("user") if isinstance(r, dict) else getattr(r, "user", None)
    return {k: m.get(k, {"action": act, "user": usr}) for k in _row_keys(r)}


def _customer(invoice_id) -> tuple[str | None, list[str], dict]:
    """The invoice's customer, every invoice id of that customer (to read which invoices a text names) and their
    amounts (to check a Total line in an edited text)."""
    con = core_views.connect()
    try:
        rows = con.execute("""SELECT customer_id, invoice_id, amount FROM raw.finance_invoices WHERE customer_id =
                              (SELECT any_value(customer_id) FROM raw.finance_invoices WHERE invoice_id = ?)""",
                           [invoice_id]).fetchall()
    finally:
        con.close()
    return (rows[0][0] if rows else None), [r[1] for r in rows], {r[1]: float(r[2] or 0) for r in rows}


TOTAL_RE = re.compile(r"\btotal\b[^$\n]{0,40}\$\s*([\d,]+(?:\.\d{1,2})?)", re.I)


def _check_total(subject, body, ids, amounts) -> None:
    """Review H, finding 6: an edited text that shows a Total must show the total of the invoices it covers (a Total
    left over from a removed invoice line is refused, never sent)."""
    want = round(sum(amounts.get(i, 0.0) for i in ids), 2)
    for m in TOTAL_RE.finditer(f"{subject}\n{body}"):
        got = float(m.group(1).replace(",", ""))
        if abs(got - want) > 0.005:
            raise ValueError(f"not queued: the edited email shows a total of ${got:,.2f}, but {', '.join(ids)} "
                             f"come{'s' if len(ids) == 1 else ''} to ${want:,.2f}; correct or remove the Total line")


def _named(subject, body, ids) -> set[str]:
    """Which of `ids` the email text names (whole invoice ids, never a prefix of a longer one)."""
    text = f"{subject}\n{body}"
    return {i for i in ids if re.search(rf"(?<![\w-]){re.escape(i)}(?![\w-])", text)}


def _template_of(item_key, template_id=None) -> str | None:
    import graduation  # noqa: PLC0415
    return template_id or dict(graduation.RULE_TEMPLATE).get(str(item_key).split(":")[2] if
                                                             str(item_key).count(":") >= 2 else "")


def group_text(as_of, keys, template_id) -> dict | None:
    """The customer email for exactly these invoices, from the template (D's drafting.build on those invoices only,
    no AI), tone-checked. None when it cannot be built as one email of that template."""
    import drafting  # noqa: PLC0415
    ids = _key_ids(keys)
    dec = pd.DataFrame({"invoice_id": ids, "outcome": "send",
                        "rule_id": [k.split(":")[2] if k.count(":") >= 2 else None for k in keys],
                        "stage": template_id})
    drf, _, _ = drafting.build(dt.date.fromisoformat(str(as_of)), decisions=dec, ai_provider=lambda *a, **k: None)
    if not len(drf) or set(drf.invoice_id) != set(ids) or set(drf.template_id) != {template_id}:
        return None
    r = drf.iloc[0]
    return {"subject": r.subject, "body": r.body, "to_name": r.to_name, "to_email": r.to_email,
            "tone_pass": bool(r.tone_pass), "tone_flags": r.tone_flags}


def _same_group(r, cust_ids, tpl) -> bool:
    """A pending row (click or auto) that is an email to this customer in this template."""
    if str(r.get("item_key", "")).startswith("crossed:"):
        return False
    rt = r.get("template_id") if isinstance(r.get("template_id"), str) else _template_of(r.get("item_key"))
    return rt == tpl and bool(set(_key_ids(_row_keys(r))) & set(cust_ids))


def queue_click(as_of, invoice_id, item_key, action, user, to_name, to_email, subject, body,
                template_id=None) -> dict:
    """A person's approval of one reminder. Exactly one queued email per customer group per release:
    * the first approval in the group queues the email; a later one joins it (the same row, never a second copy);
    * the text names exactly the approved invoices: the approved text as is when it names exactly them (the morning
      draft once the whole group is approved, or Marcus's edit), else the template rebuilt for them, tone-checked;
    * an edited text that names an invoice not approved (or leaves out one that is), or shows a Total that is not
      the total of the invoices it covers, is refused, never sent;
    * a plain approval never joins an email that holds Marcus's edited text: refused with the reason, the invoice
      stays on his list (edit it so the text names both, or leave it for the next working day) (review H, 1);
    * once the group's email has gone today, or today's release has run, the approval is queued for the next
      working day's release, its text built for that day, and the screen and the log say so (review H, 3 and 4);
    * approving an invoice already in a queued email does nothing; an edit of one is refused with a message.
    Returns what happened (lead invoice, invoice ids in the email, text_source, already_queued, release_on,
    why_later)."""
    as_of = str(as_of)
    tpl = _template_of(item_key, template_id)
    edited = action == "edited_and_approved"
    live = open_sends(as_of)
    for r in live:
        if invoice_id in _key_ids(_row_keys(r)):
            ids_q = _key_ids(_row_keys(r))
            if edited:
                raise ValueError(f"your edit was not used: {invoice_id} is already in the email queued for the "
                                 f"{release_text(as_of, release_day(r))} ({', '.join(ids_q)}), approved by "
                                 f"{approvers(r)}; nothing changed")
            return {"lead": r["invoice_id"], "invoice_ids": ids_q, "text_source": r.get("text_source"),
                    "replaced_edit": False, "already_queued": True, "release_on": release_day(r), "why_later": None}
    cid, cust_ids, amounts = _customer(invoice_id)
    release_on, why_later = as_of, None
    gone = sorted({i for r in pending_sends(as_of, "sent").to_dict("records") if _same_group(r, cust_ids, tpl)
                   for i in _key_ids(_row_keys(r))})
    if gone:
        release_on = str(next_working_day(as_of))
        why_later = f"{', '.join(gone)} already went to this customer in this reminder today; one email a day"
    elif release_ran(as_of):
        release_on = str(next_working_day(as_of))
        why_later = f"today's {release_label()} release has already run"
    ex = next((r for r in live if cid is not None and tpl is not None and release_day(r) == release_on
               and r.get("customer_id") == cid and r.get("template_id") == tpl and r.get("action") != "auto_sent"
               and not str(r.get("item_key", "")).startswith("crossed:")), None)
    if ex and ex.get("text_source") == "edit" and not edited:
        ex_ids = _key_ids(_row_keys(ex))
        raise ValueError(f"not queued: the email queued for {', '.join(ex_ids)} holds your edited text, so {invoice_id} "
                         f"was not added to it; {invoice_id} stays on your list, so press Send on it again on the next "
                         f"working day, or press Skip on it today")
    members = _members(ex) if ex else {}
    members[item_key] = {"action": action, "user": str(user).strip()}
    keys = sorted(members, key=lambda k: k.split(":")[1])
    ids = _key_ids(keys)
    named = _named(subject, body, set(cust_ids) | set(ids))
    if edited:
        if named != set(ids):
            extra, missing = sorted(named - set(ids)), sorted(set(ids) - named)
            why = "; ".join(x for x in (f"it names {', '.join(extra)}, not approved today" if extra else "",
                                        f"it leaves out {', '.join(missing)}, already in this email" if missing else "")
                            if x)
            raise ValueError(f"not queued: the edited email to this customer must name exactly the invoices it "
                             f"covers ({', '.join(ids)}); {why}")
        _check_total(subject, body, ids, amounts)
        text_source = "edit"
    elif named == set(ids) and release_on == as_of:
        text_source = "draft"
    else:
        # the template for exactly these invoices, for the day it goes (days past due as of the release day)
        if tpl is None:
            raise ValueError(f"not queued: no template known for {item_key}, so the email cannot be written for "
                             f"{', '.join(ids)} alone")
        t = group_text(release_on, keys, tpl)
        if t is None or not t["tone_pass"]:
            raise ValueError(f"not queued: the email for {', '.join(ids)} could not be written from the {tpl} "
                             f"template{': ' + t['tone_flags'] if t else ''}")
        subject, body, to_name, to_email = t["subject"], t["body"], t["to_name"], t["to_email"]
        text_source = "template"
    h = draft_hash(subject, body)
    now = dt.datetime.now().isoformat(timespec="seconds")
    lead = ex["invoice_id"] if ex else invoice_id
    with _db() as c:
        if ex:
            c.execute("""UPDATE pending_sends SET to_name = ?, to_email = ?, subject = ?, body = ?, draft_hash = ?,
                         group_keys = ?, members = ?, text_source = ? WHERE as_of = ? AND invoice_id = ?""",
                      (to_name, to_email, subject, body, h, ",".join(keys), json.dumps(members), text_source,
                       ex["as_of"], lead))
        else:
            c.execute("""INSERT OR REPLACE INTO pending_sends (as_of, invoice_id, item_key, action, user, to_name,
                         to_email, subject, body, draft_hash, queued_at, status, template_id, group_keys, customer_id,
                         members, text_source, release_on) VALUES (?,?,?,?,?,?,?,?,?,?,?, 'queued', ?,?,?,?,?,?)""",
                      (as_of, invoice_id, item_key, action, str(user).strip(), to_name, to_email, subject, body, h,
                       now, tpl, ",".join(keys), cid, json.dumps(members), text_source, release_on))
    note = f"{action}, to {to_email}, queued for {release_text(as_of, release_on)}"
    if why_later:
        note += f" ({why_later})"
    if ex:
        note += f"; joins the email already queued with {', '.join(i for i in ids if i != invoice_id)}" \
                f" (one email for {', '.join(ids)})"
    log_action(as_of, item_key, "queued_for_release", user, invoice_id, note, h)
    return {"lead": lead, "invoice_ids": ids, "text_source": text_source, "replaced_edit": False,
            "already_queued": False, "release_on": release_on, "why_later": why_later}


def pending_sends(as_of, status: str | None = None) -> pd.DataFrame:
    """The sends of the release on as_of: queued that day, or queued on an earlier day for this day's release, plus
    any still-queued send whose release day has passed (sending was paused, or no release ran that day: R4 B1)."""
    with _db() as c:
        df = pd.read_sql("""SELECT * FROM pending_sends WHERE coalesce(nullif(release_on, ''), as_of) = ?
                              OR (status = 'queued' AND coalesce(nullif(release_on, ''), as_of) < ?)
                            ORDER BY queued_at""", c, params=[str(as_of), str(as_of)])
    return df if status is None else sql("SELECT * FROM p WHERE status = ?", [status], p=df)


def later_sends(as_of) -> pd.DataFrame:
    """Approved on or before as_of, waiting for a later day's release (after the day's release ran, or after the
    group's email already went that day)."""
    with _db() as c:
        return pd.read_sql("""SELECT * FROM pending_sends WHERE status = 'queued' AND as_of <= ?
                              AND coalesce(nullif(release_on, ''), as_of) > ? ORDER BY queued_at""",
                           c, params=[str(as_of), str(as_of)])


def open_sends(as_of) -> list[dict]:
    """Every queued email not yet released whose release is as_of or later."""
    return pd.concat([pending_sends(as_of, "queued"), later_sends(as_of)], ignore_index=True).to_dict("records")


def release(as_of, user="system (release)", via=None) -> dict:
    """The release (cron at config release_hour, or the button on Marcus's screen). Every send queued for as_of is
    re-checked by engine.release_check against receipts received on or before as_of (including an unapplied receipt
    from the same payer for the exact amount) and tickets created before the release hour. Covered: dropped, logged
    dropped_at_release with "paid before send: ..." (or "held before send: ..."), never written. The rest: written to
    the outbox and logged with their approval action. With sending paused nothing moves; the queue waits.
    `user` is who ran it (the signed-in user for the button, so a backup's drops record covering_for); `via` says
    how (for example "release button") and goes in the note.
    An auto send (auto_sent) is also re-checked against graduation at the release: if its template is no longer on
    auto-send (switched back, reverted, or supervised mode back on) or its email total is over the cap, it is not
    sent and logged auto_cancelled with the reason; it waits for a click. An auto email covering several invoices
    goes only if every one of them passes; else none of it goes and the rest wait for a click. An email a person
    approved invoice by invoice is rechecked per invoice: a paid or newly held one is dropped from it (logged
    dropped_at_release), the rest go in one email rewritten from the template for them; none left, no email.
    Except Marcus's edited text (review H, finding 2): it is never rewritten. If an invoice in an edited email is
    paid or held by the release, nothing goes for that email; the rest are logged auto_cancelled with "paid or held
    since you edited; please re-check" and are back on his list. The run is recorded (table releases): an approval
    after it is queued for the next working day's release.
    The sends of the release on as_of include rows queued on an earlier day for this day (release_on)."""
    todo = pending_sends(as_of, "queued")
    if setting("sending_paused"):
        return {"released": 0, "dropped": 0, "waiting": len(todo)}
    with _db() as c:   # the day's release has run: a later approval waits for the next one (review H, finding 4)
        c.execute("INSERT OR REPLACE INTO releases VALUES (?, ?, ?)",
                  (str(as_of), dt.datetime.now().isoformat(timespec="seconds"), str(user)))
    if not len(todo):
        return {"released": 0, "dropped": 0, "waiting": 0}
    import crossed  # noqa: PLC0415
    import engine  # noqa: PLC0415
    as_of = dt.date.fromisoformat(str(as_of))
    alog = engine.action_log(as_of, ACTIONS_DB)
    via_note = f" ({via})" if via else ""
    notes = sql("SELECT * FROM t WHERE item_key LIKE 'crossed:%'", t=todo)
    todo = sql("SELECT * FROM t WHERE item_key NOT LIKE 'crossed:%'", t=todo)
    n_cancel = 0
    if len(todo):
        todo, n_cancel = _recheck_auto(as_of, todo, user, via_note)
    parts = []
    if len(todo):
        # every invoice the email names (one for a click, the whole customer group for an auto send)
        mem = sql("""SELECT t.invoice_id AS lead_id, trim(k.member_key) AS member_key,
                            split_part(trim(k.member_key), ':', 2) AS member_id,
                            t.action IN ('approved', 'edited_and_approved') AS person_approved,
                            count(*) OVER (PARTITION BY t.invoice_id) AS n_members
                     FROM t, unnest(string_split(coalesce(nullif(t.group_keys, ''), t.item_key), ',')) k(member_key)
                     WHERE trim(k.member_key) <> ''""", t=todo)
        chk = engine.release_check(as_of, mem.rename(columns={"member_id": "invoice_id"})[["invoice_id", "person_approved"]],
                                   ticket_mode="rules", alog=alog,
                                   ai_reader=ai_mode() == "live", ai_live_calls=ai_mode() == "live")
        agg = sql("""SELECT m.lead_id AS invoice_id, bool_and(c.released) AS released,
                            any_value(c.drop_kind) FILTER (WHERE NOT c.released) AS drop_kind,
                            string_agg(CASE WHEN NOT c.released THEN
                                         CASE WHEN m.n_members > 1 THEN m.member_id || ': ' ELSE '' END || c.drop_reason END,
                                       '; ' ORDER BY m.member_id) AS drop_reason
                     FROM m JOIN c ON c.invoice_id = m.member_id GROUP BY 1""", m=mem, c=chk)
        parts.append(sql("SELECT t.*, a.released, a.drop_kind, a.drop_reason FROM t JOIN a USING (invoice_id)",
                         t=todo, a=agg))
        mem_chk = sql("""SELECT m.lead_id, m.member_key, m.member_id, m.n_members, c.released, c.drop_reason
                         FROM m JOIN c ON c.invoice_id = m.member_id""", m=mem, c=chk)
    else:
        mem_chk = pd.DataFrame(columns=["lead_id", "member_key", "member_id", "n_members", "released", "drop_reason"])
    if len(notes):
        # a crossed-payment note is not a reminder: the release only confirms the receipt is still matched
        con = core_views.connect()
        try:
            ok = crossed.candidates(as_of, con, alog, None, engine.load_config(), include_done=True)
        finally:
            con.close()
        parts.append(sql("""SELECT t.*, o.invoice_id IS NOT NULL AS released,
                                   CASE WHEN o.invoice_id IS NULL THEN 'unmatched' END AS drop_kind,
                                   CASE WHEN o.invoice_id IS NULL THEN 'not sent: the receipt is no longer matched to this invoice' END AS drop_reason
                            FROM t LEFT JOIN o USING (invoice_id)""", t=notes, o=ok))
    if not parts:
        return {"released": 0, "dropped": n_cancel, "waiting": 0}
    res = pd.concat(parts, ignore_index=True)
    now = dt.datetime.now().isoformat(timespec="seconds")
    n_rel, n_drop = 0, n_cancel
    for r in res.itertuples():
        members = sql("SELECT * FROM m WHERE lead_id = ? ORDER BY member_id", [r.invoice_id], m=mem_chk)
        others = sql("SELECT * FROM m WHERE member_key <> ?", [r.item_key], m=members)
        if bool(r.released) and str(r.item_key).startswith("crossed:"):
            write_eml(as_of, r.invoice_id, r.to_name, r.to_email, r.subject, r.body, "crossed_note")
            log_action(as_of, r.item_key, crossed.NOTE_SENT, r.user, r.invoice_id,
                       f"{r.action}, to {r.to_email}, released {release_label()}", r.draft_hash)
            status, note = "sent", f"released {release_label()}"
            n_rel += 1
        elif bool(r.released):
            write_eml(as_of, r.invoice_id, r.to_name, r.to_email, r.subject, r.body, r.action,   # one email per group
                      approved_by=approvals_header(r))
            who = _members(r)
            for m in members.itertuples() if len(members) else []:
                w = who.get(m.member_key) or {"action": r.action, "user": r.user}
                log_action(as_of, m.member_key, w["action"] or r.action, w["user"] or r.user, m.member_id,
                           f"to {r.to_email}, " + (f"in one email with {', '.join(x for x in members.member_id if x != m.member_id)}, "
                                                   if len(members) > 1 else "") + f"released {release_label()}",
                           r.draft_hash)
            status, note = "sent", f"released {release_label()}"
            n_rel += 1
        elif r.action != "auto_sent" and len(members) > 1 and members.released.astype(bool).any() \
                and getattr(r, "text_source", None) == "edit":
            # Marcus's edited text names an invoice that is now paid or held: never rewritten from the template, never
            # sent as is. Nothing goes; the rest are back on his list with the reason (review H, finding 2).
            ok = members[members.released.astype(bool)]
            bad = members[~members.released.astype(bool)]
            gone = ", ".join(bad.member_id)
            for m in bad.itertuples():
                log_action(as_of, m.member_key, "dropped_at_release", user, m.member_id,
                           f"{m.drop_reason}; dropped from your edited email to {r.to_email}{via_note}", r.draft_hash)
            for m in ok.itertuples():
                log_action(as_of, m.member_key, "auto_cancelled", user, m.member_id,
                           f"not sent: your edited email also named {gone}, paid or held since you edited it "
                           f"({r.drop_reason}); the edited text was not sent and not rewritten; please re-check. "
                           f"Back on your list for the next working day{via_note}", r.draft_hash)
            status, note = "dropped", f"edited email not sent: {gone} paid or held since the edit ({r.drop_reason})"
            n_drop += 1
        elif r.action != "auto_sent" and len(members) > 1 and members.released.astype(bool).any():
            # an email a person approved invoice by invoice: the recheck applies per invoice. A paid or newly held
            # invoice is dropped from the email (logged), the rest still go in one email rewritten for them only.
            ok = members[members.released.astype(bool)]
            bad = members[~members.released.astype(bool)]
            for m in bad.itertuples():
                log_action(as_of, m.member_key, "dropped_at_release", user, m.member_id,
                           f"{m.drop_reason}; dropped from the email to {r.to_email}{via_note}", r.draft_hash)
            tpl = _template_of(r.item_key, r.template_id if isinstance(r.template_id, str) else None)
            t = group_text(as_of, list(ok.member_key), tpl) if tpl else None
            gone = ", ".join(bad.member_id)
            if t is not None and t["tone_pass"]:
                lead = ok.member_id.iloc[0]
                h = draft_hash(t["subject"], t["body"])
                write_eml(as_of, lead, t["to_name"], t["to_email"], t["subject"], t["body"], r.action,
                          approved_by=approvals_header(r, list(ok.member_key)))
                who = _members(r)
                for m in ok.itertuples():
                    w = who.get(m.member_key) or {"action": r.action, "user": r.user}
                    log_action(as_of, m.member_key, w["action"] or r.action, w["user"] or r.user, m.member_id,
                               f"to {t['to_email']}, " + (f"in one email with {', '.join(x for x in ok.member_id if x != m.member_id)}, "
                                                          if len(ok) > 1 else "") +
                               f"released {release_label()} without {gone} (dropped at the release){via_note}", h)
                with _db() as c:
                    c.execute("""UPDATE pending_sends SET subject = ?, body = ?, to_name = ?, to_email = ?, draft_hash = ?,
                                 group_keys = ?, text_source = 'template' WHERE as_of = ? AND invoice_id = ?""",
                              (t["subject"], t["body"], t["to_name"], t["to_email"], h, ",".join(ok.member_key),
                               r.as_of, r.invoice_id))
                status, note = "sent", f"released {release_label()} without {gone}: {r.drop_reason}"
                n_rel += 1
            else:
                for m in ok.itertuples():
                    log_action(as_of, m.member_key, "auto_cancelled", user, m.member_id,
                               f"not sent: {gone} was dropped from the email and it could not be rewritten for "
                               f"{', '.join(ok.member_id)}; waits for a click{via_note}", r.draft_hash)
                status, note = "dropped", r.drop_reason
                n_drop += 1
        else:
            # an invoice that failed the recheck is dropped; one that passed but shares the email waits for a click
            for m in members.itertuples() if len(members) else [None]:
                key, inv = (m.member_key, m.member_id) if m is not None else (r.item_key, r.invoice_id)
                if m is None or not bool(m.released):
                    log_action(as_of, key, "dropped_at_release", user, inv,
                               (m.drop_reason if m is not None else r.drop_reason) + via_note, r.draft_hash)
                else:
                    log_action(as_of, key, "auto_cancelled", user, inv,
                               f"not sent: in one email with {r.drop_reason}; waits for a click{via_note}", r.draft_hash)
            status, note = "dropped", r.drop_reason
            n_drop += 1
        with _db() as c:
            c.execute("UPDATE pending_sends SET status = ?, resolved_at = ?, note = ? WHERE as_of = ? AND invoice_id = ?",
                      (status, now, note, r.as_of, r.invoice_id))
    return {"released": n_rel, "dropped": n_drop, "waiting": 0}


def send_rows(b: Bundle) -> pd.DataFrame:
    """Sends the engine wants today: outcome send, not top 50, not synthetic, draft present.
    tone_pass false rows are routed to Marcus as tone failures instead."""
    return sql("""
      SELECT d.invoice_id, d.rule_id, d.stage, d.reason, d.policy_quote, dr.template_id, dr.to_name, dr.to_email,
             dr.subject, dr.body, dr.tone_pass, dr.tone_flags, dr.ai_used, u.customer_name, u.customer_id,
             u.amount, u.days_past_due, u.account_manager, u.due_date
      FROM dec d JOIN drf dr USING (invoice_id) JOIN u USING (invoice_id)
      WHERE d.outcome = 'send' AND NOT coalesce(u.is_top50, false) AND NOT coalesce(d.is_synthetic, false)
      ORDER BY u.customer_name""", dec=b.decisions, drf=b.drafts, u=b.unpaid)


def auto_allowed(as_of, supervised: bool | None = None) -> list[str]:
    """Templates that may go out without a click right now. Desk-wide automatic mode (supervised off): every template
    in config graduation_templates. Supervised mode: only those Dana has graduated. Either way never day 21, day 45,
    second reminders or calls (graduation.NEVER), whatever the config or the log says (review G, finding 2)."""
    import graduation  # noqa: PLC0415
    ok = graduation.eligible_templates(_cfg())
    sup = setting("supervised") if supervised is None else supervised
    # re-watch (Maya 4 Dec): a returning owner's first days, or a backup's first cover day, put graduated templates
    # back on the click
    held = set(rewatch_on_click(as_of, desk_wide=not sup))
    if not sup:
        return [t for t in ok if t not in held]
    return [t for t in graduation.auto_templates(as_of, actions()) if t in ok and t not in held]


# One row per email: the drafts are built per (customer, template) and one email names every invoice of the group
# with the group total. The email may go without a click only if every invoice in it passes the same gates as a
# batch approval or a send click (review G, findings 1 and 3): a plain send today (not review, top 50 or synthetic),
# tone check passed, the draft builder's auto_send flag on and no review reason, contact neither stale nor a
# fallback, nothing on hold or escalated for the customer, and the group total at or under the cap.
AUTO_GROUPS_SQL = """
WITH m AS (
  SELECT u.customer_id, dr.template_id, dr.invoice_id, u.amount, s.invoice_id IS NOT NULL AS is_send,
         coalesce(CAST(dr.tone_pass AS BOOLEAN), FALSE) AS tone_ok,
         coalesce(CAST(dr.auto_send AS BOOLEAN), FALSE) AND NOT coalesce(CAST(dr.review_required AS BOOLEAN), TRUE) AS draft_ok,
         nullif(CAST(dr.review_reason AS VARCHAR), '') AS review_reason,
         NOT coalesce(CAST(u.contact_is_stale AS BOOLEAN), FALSE)
           AND NOT coalesce(CAST(u.contact_is_fallback AS BOOLEAN), FALSE) AS contact_ok,
         'dec:' || dr.invoice_id || ':' || d.rule_id AS item_key,
         dr.to_name, dr.to_email, dr.subject, dr.body
  FROM drf dr JOIN dec d USING (invoice_id) JOIN u USING (invoice_id) LEFT JOIN s USING (invoice_id)
  WHERE dr.template_id IS NOT NULL),
held AS (SELECT DISTINCT u.customer_id FROM dec d JOIN u USING (invoice_id) WHERE d.outcome IN ('hold', 'escalate'))
SELECT m.customer_id, m.template_id, count(*) AS n_invoices, round(sum(m.amount), 2) AS total,
       min(m.invoice_id) AS invoice_id, arg_min(m.item_key, m.invoice_id) AS item_key,
       string_agg(m.item_key, ',' ORDER BY m.invoice_id) AS group_keys,
       string_agg(m.invoice_id, ', ' ORDER BY m.invoice_id) AS invoice_ids,
       arg_min(m.to_name, m.invoice_id) AS to_name, arg_min(m.to_email, m.invoice_id) AS to_email,
       arg_min(m.subject, m.invoice_id) AS subject, arg_min(m.body, m.invoice_id) AS body,
       bool_or(m.item_key IN (SELECT item_key FROM clr) OR m.invoice_id IN (SELECT invoice_id FROM taken)) AS handled,
       CASE WHEN NOT list_contains($allowed, m.template_id) THEN 'template not on auto-send'
            WHEN bool_or(NOT m.is_send) THEN 'an invoice in this email is not a plain send today'
            WHEN bool_or(NOT m.tone_ok) THEN 'the draft failed the tone check'
            WHEN bool_or(NOT m.draft_ok)
              THEN 'the draft needs a person: ' || coalesce(string_agg(DISTINCT m.review_reason, '; '), 'review flag')
            WHEN bool_or(NOT m.contact_ok) THEN 'the contact is stale or a fallback'
            WHEN m.customer_id IN (SELECT customer_id FROM held) THEN 'the customer has an invoice on hold or escalated'
            WHEN sum(m.amount) > CAST($cap AS DOUBLE)
              THEN 'email total $' || format('{:,.0f}', sum(m.amount)) || ' is over the $'
                   || format('{:,.0f}', CAST($cap AS DOUBLE)) || ' cap'
       END AS why_not
FROM m GROUP BY m.customer_id, m.template_id
ORDER BY m.customer_id, m.template_id
"""


def auto_groups(b: Bundle, allowed: list[str] | None = None) -> pd.DataFrame:
    """One row per email (customer, template) with why_not (NULL when it may go without a click) and handled (an
    invoice in it is already queued, sent or cleared today)."""
    import graduation  # noqa: PLC0415
    allowed = auto_allowed(b.as_of) if allowed is None else allowed
    drf = b.drafts.copy()
    for c in ("template_id", "tone_pass", "auto_send", "review_required", "review_reason", "to_name", "to_email",
              "subject", "body"):
        if c not in drf.columns:
            drf[c] = None
    u = b.unpaid
    for c in ("contact_is_stale", "contact_is_fallback"):
        if c not in u.columns:
            u = u.assign(**{c: None})
    pend = pending_sends(b.as_of)
    taken = sql("""SELECT invoice_id FROM p
                   UNION SELECT split_part(trim(k.mk), ':', 2) FROM p,
                         unnest(string_split(coalesce(p.group_keys, ''), ',')) k(mk) WHERE trim(k.mk) <> ''
                   UNION SELECT invoice_id FROM a WHERE action IN ('auto_sent', 'sent_on_click', 'batch_approved')
                         AND as_of = ? AND invoice_id IS NOT NULL""", [str(b.as_of)], p=pend, a=actions())
    return sql(AUTO_GROUPS_SQL, dict(allowed=list(allowed) or [""], cap=graduation.max_send_amount(_cfg())),
               drf=drf[["invoice_id", "template_id", "tone_pass", "auto_send", "review_required", "review_reason",
                        "to_name", "to_email", "subject", "body"]],
               dec=b.decisions[["invoice_id", "rule_id", "outcome"]], u=u, s=send_rows(b), clr=cleared(b.as_of),
               taken=taken)


def run_auto_sends(b: Bundle, user=None) -> int:
    """Queue today's emails that may go without a click for the release, once per day: one email per customer
    group, never one per invoice. Which templates: auto_allowed (graduated ones in supervised mode; courtesy, day7
    and failed_card in the desk-wide automatic mode; never day 21, day 45, second reminders or calls). Which emails:
    auto_groups (every invoice in the email passes the batch-approval gates and the group total is at or under config
    graduation_max_send_amount, $25,000). Everything else stays on Marcus's click. Auto sends go through the 17:00
    release, which rechecks the receipts and the graduation state. Logged as auto_sent by "system (auto-send ...)"."""
    if setting("sending_paused"):
        return 0
    if user is not None:
        start_cover_rewatch(b.as_of, user)
    supervised = setting("supervised")
    allowed = auto_allowed(b.as_of, supervised)
    n = 0
    if allowed:
        todo = sql("SELECT * FROM g WHERE why_not IS NULL AND NOT handled", g=auto_groups(b, allowed))
        for r in todo.itertuples():
            who = "system (auto-send)" if not supervised else f"system (auto-send, {r.template_id} graduated)"
            queue_send(b.as_of, r.invoice_id, r.item_key, "auto_sent", who, r.to_name, r.to_email, r.subject, r.body,
                       template_id=r.template_id, group_keys=r.group_keys)
        n = len(todo)
    if supervised:   # crossed-payment notes stay one click each unless the whole desk is automatic
        return n
    crs = sql("""SELECT * FROM c WHERE tone_pass AND item_key NOT IN (SELECT item_key FROM clr)
                 AND invoice_id NOT IN (SELECT invoice_id FROM p)""",
              c=crossed_rows(b), clr=cleared(b.as_of), p=pending_sends(b.as_of))
    for r in crs.to_dict("records"):
        queue_crossed(b.as_of, r, "auto_sent", "system (auto-send)")
    return n + len(crs)


def _rule_template() -> pd.DataFrame:
    import graduation  # noqa: PLC0415
    return pd.DataFrame(list(graduation.RULE_TEMPLATE), columns=["rule_id", "template_id"])


def _stale_auto(rows: pd.DataFrame, allowed: list[str], template_id: str | None = None) -> pd.DataFrame:
    """Auto-queued reminder rows (not crossed notes) that may no longer go without a click: template not in
    allowed (or the given template), or the email total over the cap. Adds cancel_reason."""
    import core_views as cv  # noqa: PLC0415
    import graduation  # noqa: PLC0415
    con = cv.connect()
    try:
        amt = con.execute("SELECT invoice_id, amount FROM raw.finance_invoices").df()
    finally:
        con.close()
    return sql("""
      WITH r AS (SELECT t.*, coalesce(t.template_id, rt.template_id) AS tpl FROM t
                 LEFT JOIN rt ON rt.rule_id = split_part(t.item_key, ':', 3)
                 WHERE t.action = 'auto_sent' AND t.item_key LIKE 'dec:%'),
      mem AS (SELECT r.as_of, r.invoice_id, split_part(trim(k.mk), ':', 2) AS member_id
              FROM r, unnest(string_split(coalesce(nullif(r.group_keys, ''), r.item_key), ',')) k(mk)
              WHERE trim(k.mk) <> ''),
      tot AS (SELECT mem.as_of, mem.invoice_id, sum(a.amount) AS total
              FROM mem JOIN amt a ON a.invoice_id = mem.member_id GROUP BY 1, 2)
      SELECT r.*, CASE
          WHEN r.tpl IS NULL OR NOT list_contains($allowed, r.tpl) OR r.tpl = coalesce(CAST($only AS VARCHAR), '')
            THEN 'not sent: ' || coalesce(replace(r.tpl, '_', ' '), 'this template') || ' is no longer on auto-send; it waits for a click'
          WHEN tot.total > CAST($cap AS DOUBLE)
            THEN 'not sent: email total $' || format('{:,.0f}', tot.total) || ' is over the $'
                 || format('{:,.0f}', CAST($cap AS DOUBLE)) || ' auto-send cap; it waits for a click'
        END AS cancel_reason
      FROM r LEFT JOIN tot USING (as_of, invoice_id)""",
               dict(allowed=list(allowed) or [""], only=template_id, cap=graduation.max_send_amount(_cfg())),
               t=rows, rt=_rule_template(), amt=amt)


def _cancel_rows(rows: pd.DataFrame, as_of, user, note_suffix="") -> int:
    """Mark pending auto rows dropped and log auto_cancelled (with the reason) on every invoice the email names, so
    each one is open again on Marcus's list."""
    now = dt.datetime.now().isoformat(timespec="seconds")
    for r in rows.itertuples():
        keys = r.group_keys if isinstance(r.group_keys, str) and r.group_keys.strip() else r.item_key
        for k in [x.strip() for x in keys.split(",") if x.strip()]:
            log_action(as_of, k, "auto_cancelled", user, k.split(":")[1], f"{r.cancel_reason}{note_suffix}", r.draft_hash)
        with _db() as c:
            c.execute("UPDATE pending_sends SET status = 'dropped', resolved_at = ?, note = ? WHERE as_of = ? AND invoice_id = ?",
                      (now, r.cancel_reason, str(r.as_of), r.invoice_id))
    return len(rows)


def _recheck_auto(as_of, todo: pd.DataFrame, user, via_note="") -> tuple[pd.DataFrame, int]:
    """At the release: drop (auto_cancelled, with the reason) every auto send whose template is no longer on auto-send
    or whose email total is over the cap. Returns the rows still to release and the number cancelled."""
    if "action" not in todo.columns or not (todo.action == "auto_sent").any():
        return todo, 0
    bad = sql("SELECT * FROM x WHERE cancel_reason IS NOT NULL", x=_stale_auto(todo, auto_allowed(as_of)))
    n = _cancel_rows(bad, as_of, user, via_note)
    return sql("SELECT * FROM t WHERE invoice_id NOT IN (SELECT invoice_id FROM b)", t=todo, b=bad[["invoice_id"]]), n


def cancel_auto(as_of, user, reason, template_id: str | None = None) -> int:
    """Cancel auto sends queued and not yet released (any day up to as_of) that may no longer go: the given template
    (Dana's "Back to supervised" or an auto-revert), or any template no longer allowed (supervised mode back on).
    Each is logged auto_cancelled with the reason and waits for a click (review G, finding 4)."""
    with _db() as c:
        rows = pd.read_sql("""SELECT * FROM pending_sends WHERE status = 'queued' AND action = 'auto_sent'
                              AND as_of <= ?""", c, params=[str(as_of)])
    if not len(rows):
        return 0
    bad = sql("SELECT * FROM x WHERE cancel_reason IS NOT NULL",
              x=_stale_auto(rows, auto_allowed(as_of), template_id))
    return _cancel_rows(bad, as_of, user, f" ({reason})")


# ------------------------------------------------------------------ graduation to auto-send (graduation.py)
def log_tone_failures(b: Bundle) -> int:
    """The morning's reminder drafts that failed the tone guard, logged once per (day, invoice, template) as
    tone_failed by "system (tone guard)", so the graduation tracker can count them from the log."""
    if not len(b.drafts) or "tone_pass" not in b.drafts.columns:
        return 0
    todo = sql("""SELECT DISTINCT dr.invoice_id, dr.template_id, dr.tone_flags FROM dr JOIN d USING (invoice_id)
                  WHERE d.outcome = 'send' AND NOT dr.tone_pass AND dr.template_id IS NOT NULL
                    AND 'tone:' || dr.invoice_id || ':' || dr.template_id NOT IN
                        (SELECT item_key FROM a WHERE action = 'tone_failed' AND as_of = ?)""",
               [str(b.as_of)], dr=b.drafts, d=b.decisions, a=actions())
    for r in todo.itertuples():
        log_action(b.as_of, f"tone:{r.invoice_id}:{r.template_id}", "tone_failed", "system (tone guard)",
                   r.invoice_id, str(r.tone_flags or "")[:300])
    return len(todo)


def _grad_inputs(b: Bundle):
    import engine  # noqa: PLC0415
    import graduation  # noqa: PLC0415
    return graduation, engine.action_log(b.as_of, ACTIONS_DB), engine.load_config()


def graduation_tracker(b: Bundle) -> pd.DataFrame:
    """Dana's tracker: one row per template (courtesy, day7, failed_card, then the never-eligible ones)."""
    g, alog, cfg = _grad_inputs(b)
    con = core_views.connect()
    try:
        tr = g.tracker(b.as_of, con, alog, b.match_candidates, b.ticket_signals, cfg)
    finally:
        con.close()
    # the returning owner's re-watch, per template (None when there is none)
    rw = rewatch_rows(b.as_of)
    tr["rewatch"] = tr.template_id.map(dict(zip(rw.template_id, rw.status)) if len(rw) else {})
    tr["rewatch_state"] = tr.template_id.map(dict(zip(rw.template_id, rw.state)) if len(rw) else {})
    return tr


def auto_templates(as_of) -> list[str]:
    import engine  # noqa: PLC0415
    import graduation  # noqa: PLC0415
    return graduation.auto_templates(as_of, engine.action_log(dt.date.fromisoformat(str(as_of)), ACTIONS_DB))


def approve_auto(b: Bundle, template_id, user, note=None) -> None:
    """Dana's click: auto-send on for this template only. Refused unless the tracker says it is eligible."""
    if not is_dana(user):
        raise ValueError("only Dana approves auto-send")
    tr = graduation_tracker(b)
    row = sql("SELECT * FROM t WHERE template_id = ?", [template_id], t=tr)
    if not len(row) or not bool(row.eligible_template.iloc[0]):
        raise ValueError(f"{template_id} is never eligible for auto-send")
    if not bool(row.can_approve.iloc[0]):
        raise ValueError(f"{template_id} is not eligible: {row.status.iloc[0]}")
    r = row.iloc[0]
    log_action(b.as_of, f"graduation:{template_id}", "auto_on", user, None,
               (note or "").strip() or f"{int(r.weeks_in_row)} clean weeks, {int(r.clean_sends)} clean sends, "
                                       f"0 chased, 0 tone failures")


def stop_auto(as_of, template_id, user, note=None) -> None:
    """Back to supervised for one template (Dana). Cancels that template's auto sends not yet released."""
    if not is_dana(user):
        raise ValueError("only Dana switches a template back")
    log_action(as_of, f"graduation:{template_id}", "auto_off", user, None, (note or "").strip() or "back to supervised")
    cancel_auto(as_of, user, f"{template_id.replace('_', ' ')} back to supervised", template_id)


def check_auto_reverts(b: Bundle) -> pd.DataFrame:
    """The next-morning check: a wrong chase (a send to a payer or disputer, found by this morning's matcher or
    ticket read) on a template that is on auto-send reverts that template to supervised, logged as auto_reverted
    by "system (next-morning check)". Returns the templates reverted now."""
    g, alog, cfg = _grad_inputs(b)
    con = core_views.connect()
    try:
        due = g.reverts_due(b.as_of, con, alog, b.match_candidates, b.ticket_signals, cfg)
    finally:
        con.close()
    for r in due.itertuples():
        log_action(b.as_of, f"graduation:{r.template_id}", "auto_reverted", g.REVERT_USER, r.invoice_id,
                   f"wrong chase: {r.invoice_id} sent {pd.Timestamp(r.d):%d %b} to a {r.chase} ({r.evidence}); "
                   f"back to supervised")
        cancel_auto(b.as_of, g.REVERT_USER, f"{r.template_id.replace('_', ' ')} reverted to supervised", r.template_id)
    return due


def recent_reverts(as_of, days: int = 14) -> pd.DataFrame:
    """Auto-send reverts logged in the last `days` days, for the banner."""
    return sql("""SELECT substr(item_key, 12) AS template_id, as_of, note FROM a
                  WHERE action = 'auto_reverted' AND item_key LIKE 'graduation:%'
                    AND CAST(as_of AS DATE) BETWEEN CAST(? AS DATE) - CAST(? AS INTEGER) AND CAST(? AS DATE)
                  ORDER BY ts DESC""", [str(as_of), days, str(as_of)], a=actions())


# ------------------------------------------------------------------ re-watch when the owner returns (rewatch.py)
def _rw():
    import engine  # noqa: PLC0415
    import rewatch  # noqa: PLC0415
    return rewatch, engine.action_log, _cfg()


def _desk_wide(desk_wide: bool | None) -> bool:
    """Dana's desk-wide automatic mode (supervised off): every eligible template counts as graduated for the
    re-watch (REVIEW_K M5)."""
    return (not setting("supervised")) if desk_wide is None else bool(desk_wide)


def rewatch_rows(as_of, desk_wide: bool | None = None) -> pd.DataFrame:
    rw, alog, cfg = _rw()
    d = dt.date.fromisoformat(str(as_of))
    return rw.windows(d, alog(d, ACTIONS_DB), cfg, _desk_wide(desk_wide))


def rewatch_on_click(as_of, desk_wide: bool | None = None) -> list[str]:
    """Graduated templates that wait for a click today because of a re-watch (owner return or first cover day)."""
    rw, alog, cfg = _rw()
    d = dt.date.fromisoformat(str(as_of))
    return rw.on_click(d, alog(d, ACTIONS_DB), cfg, _desk_wide(desk_wide))


def rewatch_banner(as_of, desk_wide: bool | None = None) -> str | None:
    rw, alog, cfg = _rw()
    d = dt.date.fromisoformat(str(as_of))
    return rw.banner(d, alog(d, ACTIONS_DB), cfg, _desk_wide(desk_wide))


def cover_rewatch_banner(as_of, user, desk_wide: bool | None = None) -> str | None:
    rw, alog, cfg = _rw()
    d = dt.date.fromisoformat(str(as_of))
    return rw.cover_banner(d, user, alog(d, ACTIONS_DB), cfg, _desk_wide(desk_wide))


def start_cover_rewatch(as_of, user) -> bool:
    """A backup's first page load of a cover day after the gap (config rewatch_cover_gap_days): log rewatch_cover once,
    so every graduated template waits for his click today, and cancel any auto send already queued for today."""
    rw, alog, cfg = _rw()
    d = dt.date.fromisoformat(str(as_of))
    log = alog(d, ACTIONS_DB)
    if rw.cover_day(d, log) or not rw.cover_needs_rewatch(d, user, log, cfg):
        return False
    if not graduation_auto(d) and not _desk_wide(None):
        return False
    log_action(d, f"{rw.KEY}cover:{d}", rw.COVER, user, None,
               f"first cover day after {rw.settings(cfg)['gap']} days away: graduated templates wait for a click today")
    cancel_auto(d, user, "first cover day: re-watch")
    return True


def graduation_auto(as_of) -> list[str]:
    import engine  # noqa: PLC0415
    import graduation  # noqa: PLC0415
    d = dt.date.fromisoformat(str(as_of))
    return graduation.auto_templates(d, engine.action_log(d, ACTIONS_DB))


def check_rewatch(b: Bundle) -> pd.DataFrame:
    """The morning check: a graduated template edited during the returning owner's re-watch stays on the click and
    starts a fresh count: auto_reverted by "system (re-watch)" (the graduation run restarts there)."""
    rw, alog, cfg = _rw()
    due = rw.reverts_due(b.as_of, alog(b.as_of, ACTIONS_DB), cfg, _desk_wide(None))
    for r in due.itertuples():
        log_action(b.as_of, f"graduation:{r.template_id}", "auto_reverted", rw.REVERT_USER, r.first_edit_invoice,
                   f"edited during {r.owner}'s re-watch ({r.first_edit_invoice} on {pd.Timestamp(r.first_edit_d):%d %b}): "
                   "stays on the click, fresh count of 4 clean weeks and 30 clean sends, then Dana's sign-off")
        cancel_auto(b.as_of, rw.REVERT_USER, f"{r.template_id.replace('_', ' ')} edited during the re-watch", r.template_id)
    return due


def rewatch_sign_off(as_of, template_id, user, note=None) -> None:
    """Dana's sign-off: a template sent unchanged through the re-watch comes off the click again, count kept."""
    if not is_dana(user):
        raise ValueError("only Dana signs off the re-watch")
    rw, _, _ = _rw()
    w = sql("SELECT * FROM w WHERE template_id = ?", [template_id], w=rewatch_rows(as_of))
    if not len(w) or w.state.iloc[0] != "waiting for Dana":
        raise ValueError(f"{template_id} is not waiting for a re-watch sign-off"
                         + (f" ({w.status.iloc[0]})" if len(w) else ""))
    log_action(as_of, f"{rw.KEY}{template_id}:{pd.Timestamp(w.start.iloc[0]).date()}", rw.SIGNOFF, user, None,
               (note or "").strip() or f"sent unchanged during {w.owner.iloc[0]}'s re-watch: back on auto-send, count kept")


# ------------------------------------------------------------------ disputes to fix (disputes.py)
def dispute_queue(as_of, tickets_through=None) -> pd.DataFrame:
    """Every disputed unpaid invoice on as_of with its state (to fix, with Support, arrives, fixed), cause, clock and
    routing. Read-only on build/collections.duckdb; the action log adds fixes and reissues."""
    import disputes  # noqa: PLC0415
    import engine  # noqa: PLC0415
    d = dt.date.fromisoformat(str(as_of))
    con = core_views.connect()
    try:
        return disputes.from_db(d, con, engine.action_log(d, ACTIONS_DB), _cfg(), tickets_through)
    finally:
        con.close()


def dispute_summary(dq: pd.DataFrame, as_of) -> dict:
    import disputes  # noqa: PLC0415
    return disputes.summary(dq, as_of)


def dispute_replay(as_of) -> dict:
    import disputes  # noqa: PLC0415
    con = core_views.connect()
    try:
        return disputes.replay(dt.date.fromisoformat(str(as_of)), con, _cfg())
    finally:
        con.close()


def dispute_people() -> dict:
    import disputes  # noqa: PLC0415
    return disputes.people(_cfg())


def dispute_fix_kinds() -> list[str]:
    import disputes  # noqa: PLC0415
    return list(disputes.FIX_KINDS)


def desk_owner(as_of) -> str:
    """Who runs the desk on as_of (config desk_owner and desk_owner_schedule)."""
    import desk_calendar  # noqa: PLC0415
    return desk_calendar.owner_on(as_of, _cfg())


def dispute_fixers(as_of, row_owner=None) -> list[str]:
    """Who may mark a dispute fixed on as_of: the desk owner, the item's own owner (the start-up batch) and Dana."""
    import disputes  # noqa: PLC0415
    return disputes.fixers(as_of, _cfg(), row_owner)


def fix_dispute(as_of, invoice_id, how, user, note=None, approver=None) -> None:
    """Take an invoice off "Disputes to fix": a credit note issued, reissued, or the invoice stands and the customer was
    told. Logged as dispute_fixed under the user's name; the engine releases the invoice's dispute hold from that day,
    so reminders restart on the next run (REVIEW_K M1). Server-side (REVIEW_K M2, disputes.check_fix): only the desk
    owner that day, the item's owner or Dana; an off-list promise needs Maya or the Head of Sales recorded as approver
    (logged in the note). A reissue can also be logged with "replaced by INV-x": the corrected invoice then runs its
    own reminder schedule."""
    import disputes  # noqa: PLC0415
    if how not in disputes.FIX_KINDS:
        raise ValueError(f"say how it was fixed: one of {', '.join(disputes.FIX_KINDS)}")
    dq = dispute_queue(as_of)
    row = sql("SELECT * FROM d WHERE invoice_id = ?", [invoice_id], d=dq)
    if not len(row) or row.state.iloc[0] != "to fix":
        raise ValueError(f"{invoice_id} is not on Disputes to fix on {as_of}")
    ok_by = disputes.check_fix(user, row.iloc[0].to_dict(), how, as_of, _cfg(), approver)
    log_action(as_of, f"{disputes.KEY}{invoice_id}", disputes.FIX_ACTION, user, invoice_id,
               how + (f"; off-list promise approved by {ok_by}" if ok_by else "")
               + (f": {note.strip()}" if note and note.strip() else ""))


SEND_ACTIONS = ("auto_sent", "sent_on_click", "batch_approved", "approved", "edited_and_approved")


def is_first_run(as_of) -> bool:
    """True until any message has gone out on an earlier morning (the day-one catch-up)."""
    return int(sql(f"SELECT count(*) AS n FROM a WHERE action IN {SEND_ACTIONS} AND as_of < ?", [str(as_of)],
                   a=actions()).n.iloc[0]) == 0


def batch_groups(b: Bundle, items: pd.DataFrame) -> pd.DataFrame:
    """The waiting send clicks (not cleared, not top 50, tone passed, contact not stale or fallback),
    one row per message with its template, for the first-run batch approval."""
    return sql("""
      SELECT s.template_id, s.invoice_id, i.item_key, s.customer_name, s.amount, s.days_past_due, s.to_name, s.to_email,
             s.subject, s.body, s.stage
      FROM s JOIN i USING (invoice_id) JOIN u USING (invoice_id)
      WHERE i.kind = 'send_click' AND s.tone_pass AND NOT coalesce(u.is_top50, false)
        AND NOT coalesce(u.contact_is_stale, false) AND NOT coalesce(u.contact_is_fallback, false)
      ORDER BY s.template_id, s.customer_name""", s=send_rows(b), i=items, u=b.unpaid)


def batch_send(b: Bundle, items: pd.DataFrame, template_id: str, user) -> int:
    """One click for one template group, queued for the release. Each invoice is approved as by its own click, so
    invoices of one customer go in one email (queue_click), never one copy per invoice; an invoice skipped or held
    first is not in it. Each invoice gets its own log line when it goes. Returns the number of invoices approved.
    Raises RuntimeError at the first queue if sending is paused; nothing is half logged. An invoice that cannot be
    queued (for example its customer's queued email holds Marcus's edited text) does not stop the others: they are
    queued, then a ValueError names each one left on his list and why."""
    g = batch_groups(b, items)
    g = g[g.template_id == template_id]
    refused = []
    for r in g.itertuples():
        try:
            queue_send(b.as_of, r.invoice_id, r.item_key, "batch_approved", user, r.to_name, r.to_email, r.subject,
                       r.body, template_id=r.template_id)
        except ValueError as e:
            refused.append(f"{r.invoice_id}: {e}")
    if refused:
        raise ValueError(f"{len(g) - len(refused)} of {len(g)} queued; still on your list: " + " | ".join(refused))
    return len(g)


def sent_log(day) -> pd.DataFrame:
    return sql("""SELECT ts, invoice_id, action, user, note, draft_hash FROM a
                  WHERE as_of = ? AND action IN ('auto_sent', 'sent_on_click', 'batch_approved', 'approved', 'edited_and_approved',
                                                 'crossed_note_sent')
                  ORDER BY ts""", [str(day)], a=actions())


def append_cash_application(as_of, payment_id, invoice_id, amount, user):
    p = OUTBOX / "cash_application_export.csv"
    p.parent.mkdir(parents=True, exist_ok=True)
    new = not p.exists()
    with p.open("a") as f:
        if new:
            f.write("as_of,payment_id,invoice_id,amount,confirmed_by,confirmed_at\n")
        f.write(f"{as_of},{payment_id},{invoice_id},{amount},{user},{dt.datetime.now().isoformat(timespec='seconds')}\n")


# ------------------------------------------------------------------ the three queues
CROSSED_EMPTY = ["item_key", "invoice_id", "customer_name", "amount", "to_name", "to_email", "subject", "body",
                 "tone_pass", "tone_flags", "reminder_date", "received_date", "payment_id", "matched_how",
                 "reminder_kind", "template_id"]


def crossed_rows(b: Bundle) -> pd.DataFrame:
    """Crossed-payment notes owed this morning (collections/crossed.py), drafted and tone-checked. Not for a top 50
    account (Dana's) or an invoice with no contact email."""
    import crossed  # noqa: PLC0415
    import engine  # noqa: PLC0415
    cfg = engine.load_config()
    con = core_views.connect()
    try:
        c = crossed.candidates(b.as_of, con, engine.action_log(b.as_of, ACTIONS_DB), b.match_candidates, cfg)
    finally:
        con.close()
    if not len(c):
        return pd.DataFrame({k: pd.Series(dtype=object) for k in CROSSED_EMPTY})
    base = sql("""SELECT c.*, i.customer_name, i.amount, i.contact_name AS to_name, i.contact_email AS to_email
                  FROM c JOIN i USING (invoice_id)
                  WHERE NOT coalesce(i.is_top50, false) AND i.contact_email IS NOT NULL""", c=c, i=b.inv)
    out = []
    for r in base.to_dict("records"):
        s, body, ok, flags = crossed.draft(r, sql("SELECT * FROM i WHERE invoice_id = ?", [r["invoice_id"]], i=b.inv))
        out.append({**r, "subject": s, "body": body, "tone_pass": ok, "tone_flags": flags})
    return pd.DataFrame(out, columns=CROSSED_EMPTY) if out else pd.DataFrame({k: pd.Series(dtype=object) for k in CROSSED_EMPTY})


def queue_crossed(as_of, row, action, user) -> None:
    """One click (or auto mode): the crossed-payment note waits for the release like every other email."""
    if not bool(row["tone_pass"]):
        raise ValueError("the note failed the tone guard; it cannot be queued")
    queue_send(as_of, row["invoice_id"], row["item_key"], action, user, row["to_name"], row["to_email"],
               row["subject"], row["body"])


def marcus_items(b: Bundle, crossed: pd.DataFrame | None = None) -> pd.DataFrame:
    """Marcus's lane: receipts to match, tone failures, calls, reviews outside the top 50,
    and (supervised mode) every send waiting for his click. Never top 50 items."""
    supervised = setting("supervised")
    # desk-wide automatic mode: a send waits for a click unless its whole email may go on its own (auto_groups: the
    # template, the batch-approval gates on every invoice in it, and the group total at or under the $25,000 cap)
    auto_ok = (pd.DataFrame({"invoice_id": pd.Series(dtype=object)}) if supervised else
               sql("""SELECT split_part(trim(k.mk), ':', 2) AS invoice_id
                      FROM g, unnest(string_split(g.group_keys, ',')) k(mk) WHERE g.why_not IS NULL""",
                   g=auto_groups(b)))
    mc = b.match_candidates
    if "customer_name" not in mc.columns:
        mc = mc.assign(customer_name=None)
    dec = b.decisions
    for c in ("unread_tickets", "plan_item_key", "queue"):
        if c not in dec.columns:
            dec = dec.assign(**{c: None})
    return sql(f"""
    WITH u AS (SELECT * FROM unpaid WHERE NOT coalesce(is_top50, false)),
    dec_items AS (
      SELECT 'dec:' || d.invoice_id || ':' || d.rule_id AS item_key,
             CASE WHEN d.outcome = 'send' AND dr.invoice_id IS NULL THEN 'review'
                  WHEN d.outcome = 'send' AND NOT dr.tone_pass THEN 'tone_fail'
                  WHEN d.outcome = 'send' THEN 'send_click'
                  WHEN d.rule_id ILIKE '%CALL%' OR d.rule_id ILIKE '%PHONE%' THEN 'phone'
                  ELSE 'review' END AS kind,
             d.invoice_id, NULL::VARCHAR AS payment_id, u.customer_name, u.amount, u.days_past_due
      FROM dec d JOIN u USING (invoice_id) LEFT JOIN drf dr USING (invoice_id)
      WHERE (d.outcome = 'human_review' OR (d.outcome = 'send' AND (dr.invoice_id IS NULL
                                            OR NOT dr.tone_pass OR {str(supervised).lower()}
                                            OR d.invoice_id NOT IN (SELECT invoice_id FROM auto_ok))))
        -- Dana's calls (COO: $5,000 or more) are on her screen; a missed plan instalment is one item per account
        AND coalesce(d.queue, 'marcus') <> 'dana' AND d.rule_id <> 'REVIEW_PLAN_MISSED'),
    plan_items AS (
      SELECT d.plan_item_key AS item_key, 'plan_missed' AS kind, min(d.invoice_id) AS invoice_id,
             NULL::VARCHAR AS payment_id, any_value(u.customer_name) AS customer_name, sum(u.amount) AS amount,
             max(u.days_past_due) AS days_past_due
      FROM dec d JOIN u USING (invoice_id)
      WHERE d.rule_id = 'REVIEW_PLAN_MISSED' AND d.plan_item_key IS NOT NULL
      GROUP BY d.plan_item_key),
    -- one "read this ticket" item per vague ticket that pauses an account (COO: paused until someone has read it)
    read_items AS (
      SELECT 'ticket:' || t.ticket_id AS item_key, 'ticket_read' AS kind, any_value(t.invoice_id) AS invoice_id,
             NULL::VARCHAR AS payment_id, any_value(t.customer_name) AS customer_name, sum(t.amount) AS amount,
             max(t.days_past_due) AS days_past_due
      FROM (SELECT trim(unnest(string_split(d.unread_tickets, ','))) AS ticket_id, d.invoice_id, u.customer_name,
                   u.amount, u.days_past_due
            FROM dec d JOIN u USING (invoice_id)
            WHERE d.rule_id = 'HOLD_TICKET_UNREAD' AND d.unread_tickets IS NOT NULL) t
      GROUP BY t.ticket_id),
    rc_items AS (
      SELECT 'rcpt:' || m.payment_id AS item_key, 'receipt' AS kind, NULL::VARCHAR AS invoice_id, m.payment_id,
             r.payer_name AS customer_name, r.amount, NULL::BIGINT AS days_past_due
      FROM (SELECT payment_id FROM mc GROUP BY 1 HAVING bool_and(band <> 'auto')) m
      JOIN rec r USING (payment_id)),
    -- crossed-payment notes (COO 2026-12-04): one click each, queued for the release
    crossed_items AS (
      SELECT c.item_key, 'crossed_note' AS kind, c.invoice_id, c.payment_id, c.customer_name, c.amount,
             NULL::BIGINT AS days_past_due
      FROM crs c),
    -- AI-added holds (Holds live): one item per ticket, the quote inline, one-click Release (Maya, 2026-12-04)
    ai_items AS (
      SELECT a.item_key, 'ai_hold' AS kind, a.invoice_id, NULL::VARCHAR AS payment_id, a.customer_name, a.amount,
             a.days_past_due
      FROM aih a),
    -- AI reads that failed the checker (quote not verbatim, wrong account) after one retry: no hold, Marcus sees it
    check_items AS (
      SELECT c.item_key, 'ai_check' AS kind, NULL::VARCHAR AS invoice_id, NULL::VARCHAR AS payment_id,
             c.customer_name, NULL::DOUBLE AS amount, NULL::BIGINT AS days_past_due
      FROM aich c),
    items AS (SELECT * FROM dec_items UNION ALL SELECT * FROM read_items UNION ALL SELECT * FROM plan_items
              UNION ALL SELECT * FROM rc_items UNION ALL SELECT * FROM crossed_items UNION ALL SELECT * FROM ai_items
              UNION ALL SELECT * FROM check_items)
    SELECT i.*, CASE kind WHEN 'receipt' THEN {MINUTES['receipt']} WHEN 'tone_fail' THEN {MINUTES['tone_fail']}
                          WHEN 'phone' THEN {MINUTES['phone']} WHEN 'send_click' THEN {MINUTES['send_click']}
                          WHEN 'crossed_note' THEN {MINUTES['send_click']}
                          WHEN 'ai_hold' THEN {MINUTES['am_ask']} WHEN 'ai_check' THEN {MINUTES['am_ask']}
                          ELSE {MINUTES['review']} END AS minutes,
           CASE kind WHEN 'receipt' THEN 0 WHEN 'ticket_read' THEN 1 WHEN 'ai_hold' THEN 1 WHEN 'ai_check' THEN 1 WHEN 'plan_missed' THEN 1 WHEN 'tone_fail' THEN 2 WHEN 'review' THEN 3
                     WHEN 'phone' THEN 4 ELSE 5 END AS ord
    FROM items i WHERE item_key NOT IN (SELECT item_key FROM clr)
    ORDER BY ord, amount DESC""",
               dec=dec, unpaid=b.unpaid, drf=b.drafts, mc=mc, rec=b.receipts, clr=cleared(b.as_of), auto_ok=auto_ok,
               aih=ai_hold_items(b, "marcus")[["item_key", "invoice_id", "customer_name", "amount", "days_past_due"]],
               aich=ai_check_failures(b)[["item_key", "customer_name"]],
               crs=(crossed if crossed is not None else crossed_rows(b))[["item_key", "invoice_id", "payment_id",
                                                                         "customer_name", "amount"]])


def holds(b: Bundle) -> pd.DataFrame:
    """Every hold with owner, age in days and release condition. Age counts from hold_since
    (the ticket, receipt or due date that started it); release logged by AM or finance clears it."""
    dec = b.decisions if "linked_dispute" in b.decisions.columns else b.decisions.assign(linked_dispute=None)
    return sql("""
      SELECT d.invoice_id, d.rule_id, d.reason, coalesce(d.hold_owner, d.owner) AS owner, d.release_condition, d.evidence_ids, d.policy_quote,
             d.is_synthetic, u.customer_name, u.customer_id, u.amount, u.days_past_due, u.account_manager,
             coalesce(u.is_top50, false) AS is_top50,
             coalesce(d.hold_since::DATE, u.due_date::DATE) AS hold_since,
             CAST(? AS DATE) - coalesce(d.hold_since::DATE, u.due_date::DATE) AS age_days,
             d.linked_dispute,
             CASE WHEN d.rule_id = 'HOLD_ACCOUNT_DISPUTE' THEN 'Account paused: dispute'
                  WHEN d.rule_id = 'HOLD_TICKET_UNREAD' THEN 'Account paused: ticket not read'
                  WHEN d.rule_id = 'HOLD_BY_PERSON' THEN 'Held by a person'
                  WHEN d.rule_id = 'HOLD_PAYMENT_PLAN' THEN 'Payment plan'
                  WHEN d.rule_id IN ('HOLD_AI_READER', 'HOLD_AI_READER_UNREAD') THEN 'AI reader (added hold)'
                  WHEN d.rule_id ILIKE '%DISPUTE%' THEN 'Dispute' WHEN d.rule_id ILIKE '%PAYMENT%' THEN 'Possible payment'
                  WHEN d.rule_id ILIKE '%CARD%' THEN 'Card retry window' WHEN d.rule_id ILIKE '%ESCALATION%' THEN 'Open escalation'
                  ELSE 'Other' END AS reason_group,
             rel.user AS released_by
      FROM dec d JOIN u USING (invoice_id)
      LEFT JOIN (SELECT invoice_id, last(user ORDER BY ts) AS user FROM a
                 WHERE action = 'hold_released' AND as_of <= ? GROUP BY 1) rel USING (invoice_id)
      WHERE d.outcome = 'hold'
      ORDER BY age_days DESC, u.amount DESC""",
               [b.as_of, str(b.as_of)], dec=dec, u=b.unpaid, a=actions())


def holds_by_reason_age(h: pd.DataFrame) -> pd.DataFrame:
    return sql(f"""SELECT reason_group AS "Reason",
                     count(*) FILTER (WHERE age_days <= {HOLD_TO_DANA_DAYS}) AS "Up to 14 days",
                     count(*) FILTER (WHERE age_days > {HOLD_TO_DANA_DAYS} AND age_days <= 30) AS "15 to 30 days",
                     count(*) FILTER (WHERE age_days > 30) AS "Over 30 days",
                     sum(amount) AS dollars, sum(amount) FILTER (WHERE age_days > 30) AS dollars_over_30
                   FROM h GROUP BY 1 ORDER BY dollars DESC""", h=h)


def dana_calls(b: Bundle) -> pd.DataFrame:
    """Overdue invoices at top 50 accounts with a one-line point for the call."""
    return sql("""
      SELECT u.arr_rank, u.customer_name, u.customer_id, u.arr_asof, u.invoice_id, u.amount, u.days_past_due,
             u.contact_name, u.contact_email, u.account_manager, d.outcome, d.reason, d.rule_id,
             h.median_days_late, h.n_paid,
             (SELECT string_agg(DISTINCT s.ticket_id || ' (' || t.status_asof || ', ' || strftime(t.created_at, '%d %b') || ')', ', ')
              FROM sig s JOIN tix t USING (ticket_id) WHERE s.invoice_id = u.invoice_id) AS dispute_tickets,
             'They owe $' || format('{:,.0f}', u.amount) || ', ' || u.days_past_due || ' days late.' ||
               CASE WHEN d.outcome = 'hold' THEN ' On hold, do not ask for payment: ' || regexp_replace(d.reason, '^[A-Z][a-z]+: ', '')
                    WHEN d.outcome = 'escalate' THEN ' Escalated: ' || regexp_replace(d.reason, '^[A-Z][a-z]+: ', '')
                    WHEN h.median_days_late IS NOT NULL THEN ' Usually pays ' || CAST(h.median_days_late AS INTEGER) || ' days late.'
                    ELSE '' END AS point
      FROM unpaid u LEFT JOIN dec d USING (invoice_id) LEFT JOIN ph h ON h.customer_id = u.customer_id
      WHERE coalesce(u.is_top50, false) AND u.days_past_due > 0
        AND 'call:' || u.invoice_id NOT IN (SELECT item_key FROM clr)
      ORDER BY u.arr_rank""",
               unpaid=b.unpaid, dec=b.decisions, ph=b.pay_hist, sig=b.ticket_signals, tix=b.tickets,
               clr=cleared(b.as_of))


def dana_ticket_reads(b: Bundle) -> pd.DataFrame:
    """Vague tickets pausing an account that Dana reads: every top 50 account (Marcus never sees top 50), and any
    account whose ticket has been unread for 14 days (hold_escalated_to_vp; it does not expire, it escalates)."""
    dec = b.decisions
    for c in ("unread_tickets", "hold_escalated_to_vp"):
        if c not in dec.columns:
            dec = dec.assign(**{c: None})
    return sql("""
      SELECT trim(t.ticket_id) AS ticket_id, any_value(u.customer_name) AS customer_name,
             any_value(d.invoice_id) AS invoice_id, sum(u.amount) AS amount, any_value(d.reason) AS reason,
             bool_or(coalesce(d.hold_escalated_to_vp, false)) AS escalated
      FROM dec d JOIN unpaid u USING (invoice_id), unnest(string_split(d.unread_tickets, ',')) t(ticket_id)
      WHERE d.rule_id = 'HOLD_TICKET_UNREAD' AND (coalesce(u.is_top50, false) OR coalesce(d.hold_escalated_to_vp, false))
        AND 'ticket:' || trim(t.ticket_id) NOT IN (SELECT item_key FROM clr)
      GROUP BY 1 ORDER BY 1""", dec=dec, unpaid=b.unpaid, clr=cleared(b.as_of))


def dana_big_calls(b: Bundle) -> pd.DataFrame:
    """Calls the COO moved to Dana (rule REVIEW_CALL_DANA: invoice of $5,000 or more, outside the top 50)."""
    if "queue" not in b.decisions.columns:
        return pd.DataFrame(columns=["invoice_id", "rule_id", "reason", "customer_name", "customer_id", "amount",
                                     "days_past_due", "contact_name", "contact_email"])
    return sql("""
      SELECT d.invoice_id, d.rule_id, d.reason, u.customer_name, u.customer_id, u.amount, u.days_past_due,
             u.contact_name, u.contact_email
      FROM dec d JOIN unpaid u USING (invoice_id)
      WHERE d.rule_id = 'REVIEW_CALL_DANA' AND 'dec:' || d.invoice_id || ':' || d.rule_id NOT IN (SELECT item_key FROM clr)
      ORDER BY u.amount DESC""", dec=b.decisions, unpaid=b.unpaid, clr=cleared(b.as_of))


def plan_vp_max_days() -> int:
    """Longest plan Dana approves on her own (config plan_vp_max_days); labels read it, never a literal."""
    import plans as plans_mod  # noqa: PLC0415
    return plans_mod.vp_max_days(_cfg())


def dana_plan_approvals(as_of) -> pd.DataFrame:
    """Imported plans longer than policy lets the VP Finance approve on her own (plans.vp_max_days, config
    plan_vp_max_days): flagged plans.approval_label() ("over N days: needs CFO approval (currently the CEO)") until
    Dana logs plan_approved (item_key planapproval:<customer_id>)."""
    import plans as plans_mod  # noqa: PLC0415
    import yaml_cache  # noqa: PLC0415
    cfg = yaml_cache.load(HERE / "config.yaml") or {}
    pl = plans_mod.load(TOOL / cfg.get("payment_plans_file", "state/payment_plans.csv"))
    if not len(pl):
        return plans_mod.approvals(pl, cfg=cfg)
    return plans_mod.approvals(pl, cleared(as_of).item_key.tolist(), cfg=cfg)


def approve_plan(as_of, customer_id, user, note=None) -> None:
    """Dana approves a plan flagged plans.approval_label() (longer than plan_vp_max_days: she has taken it to the CFO
    role)."""
    if not is_dana(user):
        raise ValueError("only Dana (VP Finance) approves a payment plan")
    log_action(as_of, f"planapproval:{customer_id}", "plan_approved", user, None, (note or "").strip() or None)


def dana_old_holds(h: pd.DataFrame) -> pd.DataFrame:
    return sql(f"SELECT * FROM h WHERE age_days > {HOLD_TO_DANA_DAYS} AND released_by IS NULL ORDER BY amount DESC", h=h)


def escalations(b: Bundle) -> pd.DataFrame:
    return sql("""SELECT d.*, u.customer_name, u.amount, u.days_past_due FROM dec d JOIN u USING (invoice_id)
                  WHERE d.outcome = 'escalate' AND 'dec:' || d.invoice_id || ':' || d.rule_id NOT IN (SELECT item_key FROM clr)
                  ORDER BY u.amount DESC""", dec=b.decisions, u=b.unpaid, clr=cleared(b.as_of))


def am_asks(h: pd.DataFrame, as_of) -> pd.DataFrame:
    """Disputed holds become a yes/no question to the account manager."""
    return sql("""SELECT * FROM h WHERE reason_group = 'Dispute' AND released_by IS NULL
                  AND 'am:' || invoice_id || ':' || ? NOT IN (SELECT item_key FROM a WHERE action = 'am_still_disputed')
                  ORDER BY account_manager, amount DESC""", [str(as_of)], h=h, a=actions())


# ------------------------------------------------------------------ since yesterday
def changes(today: Bundle, yday: Bundle) -> pd.DataFrame:
    """What changed between yesterday's decisions and today's, one plain sentence per row."""
    return sql("""
      WITH t AS (SELECT d.invoice_id, d.outcome, d.reason, u.customer_name, u.amount, coalesce(u.is_top50, false) AS is_top50
                 FROM dt d JOIN ut u USING (invoice_id)),
           y AS (SELECT d.invoice_id, d.outcome, u.customer_name, u.amount, coalesce(u.is_top50, false) AS is_top50
                 FROM dy d JOIN uy u USING (invoice_id))
      SELECT * FROM (
        SELECT 'paid' AS kind, y.customer_name, y.invoice_id, y.amount,
               'Paid and applied since yesterday.' AS what, y.is_top50
        FROM y WHERE y.invoice_id NOT IN (SELECT invoice_id FROM ut) AND y.outcome <> 'no_action'
        UNION ALL
        SELECT 'new_' || t.outcome, t.customer_name, t.invoice_id, t.amount,
               CASE WHEN regexp_matches(t.reason, '^[A-Z][a-z]+:') THEN 'New. ' || t.reason
                    ELSE CASE t.outcome WHEN 'hold' THEN 'Newly held: ' WHEN 'escalate' THEN 'Newly escalated: '
                              WHEN 'human_review' THEN 'Needs a person: ' WHEN 'send' THEN 'Reminder due: ' END || t.reason END,
               t.is_top50
        FROM t LEFT JOIN y USING (invoice_id)
        WHERE t.outcome IN ('hold', 'escalate', 'human_review', 'send') AND coalesce(y.outcome, '') <> t.outcome
        UNION ALL
        SELECT 'released', t.customer_name, t.invoice_id, t.amount, 'No longer held (was ' || y.outcome || ').', t.is_top50
        FROM t JOIN y USING (invoice_id) WHERE y.outcome IN ('hold', 'escalate') AND t.outcome NOT IN ('hold', 'escalate'))
      ORDER BY CASE WHEN kind LIKE 'new_hold' OR kind LIKE 'new_escalate' THEN 0 WHEN kind = 'released' THEN 1
                    WHEN kind = 'paid' THEN 2 ELSE 3 END, amount DESC""",
               dt=today.decisions, ut=today.unpaid, dy=yday.decisions, uy=yday.unpaid)


# ------------------------------------------------------------------ headline numbers (all SQL)
def headline(b: Bundle, items: pd.DataFrame) -> dict:
    return sql("""SELECT
        (SELECT count(*) FROM u WHERE days_past_due > 0) AS n_overdue,
        (SELECT coalesce(sum(amount), 0) FROM u WHERE days_past_due > 0) AS overdue_amount,
        (SELECT count(*) FROM u) AS n_unpaid,
        (SELECT coalesce(sum(amount), 0) FROM u) AS unpaid_amount,
        (SELECT count(*) FROM i) AS n_items,
        (SELECT coalesce(sum(minutes), 0) FROM i) AS minutes,
        (SELECT count(*) FROM i WHERE kind = 'send_click') AS n_send_clicks,
        (SELECT count(*) FROM i WHERE kind <> 'send_click') AS n_decisions""",
               u=b.unpaid, i=items).iloc[0].to_dict()


def recon_summary(rc: pd.DataFrame) -> dict:
    return sql("""SELECT count(*) FILTER (WHERE lower(result) = 'pass') AS n_pass,
                         count(*) FILTER (WHERE lower(result) = 'fail') AS n_fail,
                         count(*) FILTER (WHERE lower(result) = 'warn') AS n_warn, count(*) AS n,
                         max(as_of)::DATE AS as_of, max(checked_at) AS checked_at
                  FROM rc WHERE severity <> 'info'""", rc=rc).iloc[0].to_dict()


def overdue_same_day_last_year(as_of) -> dict:
    con = core_views.connect()
    try:
        return con.execute("""SELECT CAST(? AS DATE) - INTERVAL 1 YEAR AS day, count(*) AS n, coalesce(sum(amount), 0) AS amount
            FROM core.invoice_state(CAST(CAST(? AS DATE) - INTERVAL 1 YEAR AS DATE))
            WHERE is_unpaid_ledger AND days_past_due > 0""", [as_of, as_of]).df().iloc[0].to_dict()
    finally:
        con.close()


def supervised_stats(as_of) -> dict:
    """Shadow-mode evidence for Dana: how often Marcus sent a draft as is, edited it, or skipped it."""
    return sql("""SELECT count(*) FILTER (WHERE action = 'sent_on_click') AS sent_as_is,
                         count(*) FILTER (WHERE action = 'edited_and_approved') AS edited,
                         count(*) FILTER (WHERE action = 'batch_approved') AS batched,
                         count(*) FILTER (WHERE action = 'skipped') AS skipped
                  FROM a WHERE as_of <= ?""", [str(as_of)], a=actions()).iloc[0].to_dict()


def count_sum(df: pd.DataFrame, col="amount") -> dict:
    if not len(df):
        return {"n": 0, "amount": 0.0}
    return sql(f"SELECT count(*) AS n, coalesce(sum({col}), 0) AS amount FROM df", df=df).iloc[0].to_dict()


# ------------------------------------------------------------------ Maya's headline metrics (Dana's strip)
def month_end_for(as_of) -> dt.date:
    v = sql("""SELECT CASE WHEN d = last_day(d) THEN d ELSE last_day(d - INTERVAL 1 MONTH) END::DATE AS me
               FROM (SELECT CAST(? AS DATE) AS d)""", [as_of]).me.iloc[0]
    return pd.Timestamp(v).date()


def maya_metrics(b: Bundle) -> dict:
    """Maya's definitions, at b.as_of (the COO: month-end overdue dollars, after matching, the same
    cut-off every month, disputed dollars on their own line). One DuckDB query.
      overdue_before_matching  unpaid and past due (finance.overdue_now: overdue or payment_failed)
      matched_amount           the part already paid: the auto-band match of an unapplied receipt
      overdue_after_matching   before matching less matched_amount
      pending_receipts_amount  receipts with only ambiguous candidates (a person must pick); NOT netted
      disputed                 overdue after matching that is disputed: held under a dispute rule, or any
                               invoice a ticket disputes (a customer who also threatens to cancel is
                               escalated by B, but the invoice is still disputed)
      median_days_late         median days past due over overdue after matching"""
    mc = b.match_candidates if len(b.match_candidates) else pd.DataFrame({"invoice_id": pd.Series(dtype=str),
                                                                           "payment_id": pd.Series(dtype=str),
                                                                           "band": pd.Series(dtype=str)})
    sg = b.ticket_signals if len(b.ticket_signals) else pd.DataFrame({"invoice_id": pd.Series(dtype=str),
                                                                       "signal": pd.Series(dtype=str)})
    return sql("""
      WITH auto AS (SELECT DISTINCT invoice_id FROM mc WHERE band = 'auto' AND invoice_id IS NOT NULL),
      od AS (SELECT * FROM u WHERE days_past_due > 0 AND invoice_id NOT IN (SELECT invoice_id FROM auto)),
      disp AS (SELECT invoice_id FROM d WHERE outcome = 'hold' AND rule_id = 'HOLD_DISPUTE'
               UNION SELECT invoice_id FROM sg WHERE signal = 'dispute' AND invoice_id IS NOT NULL),
      pend AS (SELECT DISTINCT payment_id FROM mc WHERE invoice_id IN (SELECT invoice_id FROM u WHERE days_past_due > 0)
               AND payment_id NOT IN (SELECT payment_id FROM mc WHERE band = 'auto'))
      SELECT CAST(? AS DATE) AS day, count(*) AS n_overdue, coalesce(sum(amount), 0) AS overdue_after_matching,
             median(days_past_due) AS median_days_late,
             count(*) FILTER (WHERE invoice_id IN (SELECT invoice_id FROM disp)) AS n_disputed,
             coalesce(sum(amount) FILTER (WHERE invoice_id IN (SELECT invoice_id FROM disp)), 0) AS disputed,
             (SELECT count(*) FROM u WHERE days_past_due > 0) AS n_before_matching,
             (SELECT coalesce(sum(amount), 0) FROM u WHERE days_past_due > 0) AS overdue_before_matching,
             (SELECT count(*) FROM u WHERE days_past_due > 0 AND invoice_id IN (SELECT invoice_id FROM auto)) AS n_matched,
             (SELECT coalesce(sum(amount), 0) FROM u WHERE days_past_due > 0 AND invoice_id IN (SELECT invoice_id FROM auto)) AS matched_amount,
             (SELECT count(*) FROM pend) AS n_pending_receipts,
             (SELECT coalesce(sum(r.amount), 0) FROM r WHERE r.payment_id IN (SELECT payment_id FROM pend)) AS pending_receipts_amount
      FROM od""", [b.as_of], u=b.unpaid, mc=mc, d=b.decisions, sg=sg, r=b.receipts).iloc[0].to_dict()


if __name__ == "__main__":   # run.sh: the daily expiry check on labelled examples
    if "--expiry-check" in sys.argv:
        print(f"labelled examples deleted: {daily_expiry_check()}")
