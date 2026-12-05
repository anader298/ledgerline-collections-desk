"""Workstream F: evaluation harness. One command:

    (from the folder that holds tool/)
    .venv/bin/python -I tool/eval/run_eval.py

Replays every day from 2026-07-01 to 2026-10-31 through the tool's own code with as_of,
scores it against truth the tool never sees (bank receipts, tickets labelled by reading each one, AI-assisted), and writes
tool/build/out/eval_*.parquet plus tool/docs/EVALUATION.md.

Division of labour (hard rule, all math in DuckDB): this file only CALLS the tool and LOADS its
outputs into TEMP tables. Every count, sum, share and minute is computed by tool/sql/f_eval.sql.
Python formats the results; it does no arithmetic on them.

Each component (B decisions, B ticket signals, C matching, D drafts, D tone) is used if it
exists and skipped (reported as pending) if not. While B is missing, a labelled rules-only
"reference" policy written in SQL stands in, so the harness still produces numbers.
collections.duckdb is opened read only.
"""
from __future__ import annotations

import argparse
import datetime as dt
import importlib
import inspect
import json
import os
import re
import shutil
import sys
import tempfile
import time
import traceback
from pathlib import Path

import duckdb
import pandas as pd

TOOL = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(TOOL / "collections"))
import core_views  # noqa: E402

OUT = TOOL / "build" / "out"
SQL = TOOL / "sql" / "f_eval.sql"
LABELS = TOOL / "eval" / "labels"
SYNTH = TOOL / "fixtures" / "synthetic" / "cases.csv"
DOC = TOOL / "docs" / "EVALUATION.md"
# The data room is not in the repo: DATA_ROOM (as run.sh, the Makefile and collections/build.py read it)
DATA_ROOM_TEMPLATES = Path(os.environ.get("DATA_ROOM") or Path(__file__).resolve().parents[1].parent / "ledgerline-data-room") / "docs" / "templates"

# The 7 receipts unapplied on 2026-10-31 have no invoice_id in the data. Lead's hand label (plan 05, C).
LIVE_TRUTH = [
    ("PAY-65750", "INV-25784", "auto"), ("PAY-65766", "INV-25806", "auto"), ("PAY-65796", "INV-25951", "auto"),
    ("PAY-65805", None, "ambiguous"), ("PAY-65806", "INV-25845", "auto"), ("PAY-65807", "INV-25937", "auto"),
    ("PAY-65808", "INV-25867", "auto"),
]
KINGSWAY = "INV-25469"  # one of PAY-65805's two candidates, used only to find the customer id

STATE_COLS = ["as_of", "invoice_id", "customer_id", "customer_name", "customer_name_master", "type", "issue_date",
              "due_date", "amount", "payment_method", "days_past_due", "days_since_issue", "is_top50", "arr_rank",
              "contact_is_stale", "contact_email", "account_manager", "status_asof"]
MATCH_COLS = ["as_of", "payment_id", "invoice_id", "customer_id", "band", "score", "rank", "is_top",
              "n_candidates", "block_customer_reminders", "receipt_amount", "received_date"]
DEC_COLS = ["as_of", "invoice_id", "outcome", "rule_id", "stage", "reason", "owner", "unread_tickets"]

LOG: list[str] = []
INPUTS = OUT / "eval_inputs"
INPUT_TABLES = ["f_days", "f_state", "f_match", "f_match_bt", "f_tool_dec", "f_signals", "f_drafts", "f_tone",
                "f_labels", "f_live_truth", "f_synthetic", "f_components"]


def log(msg: str) -> None:
    LOG.append(msg)
    print(msg, flush=True)


# ------------------------------------------------------------------ discovery of B, C, D

def _try_import(name):
    try:
        return importlib.import_module(name), None
    except Exception as e:  # noqa: BLE001
        return None, f"{type(e).__name__}: {e}"


def _call_flex(fn, **avail):
    """Call fn with whichever of the available keyword arguments it accepts."""
    sig = inspect.signature(fn)
    kw = {}
    for p in sig.parameters.values():
        if p.name in avail:
            kw[p.name] = avail[p.name]
    for alias, key in (("date", "as_of"), ("day", "as_of"), ("asof", "as_of"), ("connection", "con")):
        if alias in sig.parameters and key in avail and alias not in kw:
            kw[alias] = avail[key]
    return fn(**kw)


def _find(mod, names):
    for n in names:
        f = getattr(mod, n, None)
        if callable(f):
            return n, f
    return None, None


class OutGuard:
    """Snapshot tool/build/out before calling other workstreams' code per day, restore after,
    so a replay never overwrites the real 2026-10-31 outputs."""

    def __enter__(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="f_eval_out_"))
        self.saved = [p.name for p in OUT.glob("*") if p.is_file() and not p.name.startswith("eval_")]
        for n in self.saved:
            shutil.copy2(OUT / n, self.tmp / n)
        return self

    def __exit__(self, *exc):
        for p in OUT.glob("*"):
            if p.is_file() and not p.name.startswith("eval_") and p.name not in self.saved:
                p.unlink()
        for n in self.saved:
            shutil.copy2(self.tmp / n, OUT / n)
        shutil.rmtree(self.tmp, ignore_errors=True)
        return False


# ------------------------------------------------------------------ gathering (no math)

def days(start, end):
    d0, d1 = dt.date.fromisoformat(start), dt.date.fromisoformat(end)
    return [d0 + dt.timedelta(n) for n in range((d1 - d0).days + 1)]


def gather_state(con, ds):
    con.execute("CREATE OR REPLACE TEMP TABLE f_days (d DATE)")
    con.executemany("INSERT INTO f_days VALUES (?)", [[d] for d in ds])
    cols = ", ".join(STATE_COLS)
    con.execute(f"CREATE OR REPLACE TEMP TABLE f_state AS SELECT {cols} FROM core.invoice_state(DATE '{ds[0]}') WHERE false")
    for d in ds:
        con.execute(f"INSERT INTO f_state SELECT {cols} FROM core.invoice_state(CAST(? AS DATE)) WHERE is_unpaid_ledger", [d])


def empty(con, name, cols_sql):
    con.execute(f"CREATE OR REPLACE TEMP TABLE {name} ({cols_sql})")


def load_df(con, name, df):
    con.register("_tmp_df", df)
    con.execute(f"CREATE OR REPLACE TEMP TABLE {name} AS SELECT * FROM _tmp_df")
    con.unregister("_tmp_df")


def _match_worker(d):
    import matching  # noqa: PLC0415
    global _MCON
    if "_MCON" not in globals():
        _MCON = core_views.connect()
    c = matching.match_candidates(d, _MCON)
    return c[[x for x in MATCH_COLS if x in c.columns]] if len(c) else None


def gather_matching(con, ds, comps, bt_start, bt_end, rerun_bt=False, workers=8):
    m, err = _try_import("matching")
    if m is None or not hasattr(m, "match_candidates"):
        comps.append(("C_matching", "missing", err or "matching.match_candidates not found"))
        empty(con, "f_match", "as_of DATE, payment_id VARCHAR, invoice_id VARCHAR, customer_id VARCHAR, band VARCHAR, "
                              "score DOUBLE, rank BIGINT, is_top BOOLEAN, n_candidates BIGINT, "
                              "block_customer_reminders BOOLEAN, receipt_amount DOUBLE, received_date DATE")
    else:
        import multiprocessing as mp
        with mp.get_context("spawn").Pool(workers) as pool:
            frames = [f for f in pool.map(_match_worker, ds, chunksize=4) if f is not None]
        df = pd.concat(frames, ignore_index=True)
        df["as_of"] = pd.to_datetime(df.as_of).dt.date
        df["received_date"] = pd.to_datetime(df.received_date).dt.date
        load_df(con, "f_match", df)
        comps.append(("C_matching", "tool", f"matching.match_candidates per day, {len(ds)} days"))
    bt_path = OUT / "eval_match_backtest_raw.parquet"
    saved = OUT / "match_backtest_2022_2026.parquet"
    if not rerun_bt and saved.exists() and m is not None and saved.stat().st_mtime >= Path(m.__file__).stat().st_mtime:
        comps.append(("C_backtest", "tool", f"{saved.name} (C's own run of backtest_matching, newer than matching.py)"))
        con.execute(f"CREATE OR REPLACE TEMP TABLE f_match_bt AS SELECT * FROM read_parquet('{saved}')")
    elif m is not None and hasattr(m, "backtest_matching"):
        t = time.time()
        bt = m.backtest_matching(bt_start, bt_end, con)
        bt.to_parquet(bt_path, index=False)
        comps.append(("C_backtest", "tool", f"matching.backtest_matching({bt_start}, {bt_end}), "
                                            f"{time.time() - t:.0f}s"))
        con.execute(f"CREATE OR REPLACE TEMP TABLE f_match_bt AS SELECT * FROM read_parquet('{bt_path}')")
    else:
        comps.append(("C_backtest", "missing", "matching.backtest_matching not found"))
        empty(con, "f_match_bt", "payment_id VARCHAR, received_date DATE, amount DOUBLE, method VARCHAR, payer_name VARCHAR, "
                                 "memo VARCHAR, true_invoice_id VARCHAR, band VARCHAR, top_invoice_id VARCHAR, reasons VARCHAR, "
                                 "truth_in_candidates BOOLEAN, correct BOOLEAN")


DEC_EMPTY = ("policy VARCHAR, as_of DATE, invoice_id VARCHAR, outcome VARCHAR, rule_id VARCHAR, stage VARCHAR, "
             "reason VARCHAR, owner VARCHAR, unread_tickets VARCHAR")
MODES = {"tool_rules": "rules", "tool_ai": "eval_cached"}   # tool_ai: saved Claude labels, offline comparison only


def _decide_worker(job):
    """One (policy, day) through B's engine.decide, in a child process with its own read-only connection.
    The action log holds no sends, so the engine says what is owed that day; f_eval.sql keeps the first send
    per invoice and stage (a logged send is never repeated). It holds one kind of row: ticket_read. A vague
    ticket pauses its account until Marcus marks it read (COO, 2026-12-04). `reads` maps ticket id to the
    morning Marcus reads it (see gather_decisions); None means nobody has read anything.
    release=True adds the send-time recheck: every send the 08:00 run wants goes through engine.release_check,
    which sees receipts received on or before d and tickets created before the release hour (17:00) on d. A send
    it drops becomes outcome 'dropped', rule RELEASE_DROP_PAYMENT ("paid before send") or RELEASE_DROP_HELD."""
    policy, d, reads, release = job
    import engine  # noqa: PLC0415
    if not hasattr(engine, "_f_rules_cache"):
        engine._f_rules_cache = engine.load_rules()
        engine.load_rules = lambda *a, **k: engine._f_rules_cache  # same rules, parsed once per process
        engine._f_cfg = engine.load_config()
        engine._f_con = core_views.connect()
    rows = [(f"{day}T09:00:00", None, "ticket_read", "Marcus Bell (replay)", None, f"ticket:{t}")
            for t, day in (reads or {}).items()]
    alog = pd.DataFrame(rows, columns=["ts", "invoice_id", "action", "user", "note", "item_key"]).astype(object)
    try:
        # plans=empty: the replay never reads a local plan file or the test fixture (no plan sheet exists)
        import ticket_signals as ts  # noqa: PLC0415
        sig = ts.ticket_signals(d, engine._f_con, mode=MODES[policy], cfg=engine._f_cfg)
        no_plans = pd.DataFrame(columns=engine.PLAN_COLS)
        r = engine.decide(d, engine._f_con, cfg=engine._f_cfg, signals=sig, alog=alog, ticket_mode=MODES[policy], ai_reader=False,
                          plans=no_plans)
        r = r[[c for c in DEC_COLS if c in r.columns]].copy()
        if release and (r.outcome == "send").any():
            rc = engine.release_check(d, r[r.outcome == "send"][["invoice_id"]], engine._f_con, cfg=engine._f_cfg,
                                      signals=sig, alog=alog, ticket_mode=MODES[policy], plans=no_plans,
                                      ai_reader=False)
            drop = rc[~rc.released.astype(bool)].set_index("invoice_id")
            hit = r.invoice_id.isin(drop.index)
            if hit.any():
                k = r.loc[hit, "invoice_id"]
                r.loc[hit, "outcome"] = "dropped"
                r.loc[hit, "rule_id"] = k.map(lambda i: "RELEASE_DROP_PAYMENT" if drop.at[i, "drop_kind"] == "paid"
                                               else "RELEASE_DROP_HELD").values
                r.loc[hit, "reason"] = k.map(drop["drop_reason"]).values
        r["as_of"] = d
        r["policy"] = policy
        return r, None
    except Exception as e:  # noqa: BLE001
        return None, f"{policy} {d}: {type(e).__name__}: {e}"


READ_SQL = """
-- the first morning each vague ticket pauses an account (replay with nobody reading), and the next working
-- morning after it, when the replay has Marcus read it (Friday's on Monday, weekend's on Monday)
SELECT policy, ticket_id,
       CASE dayofweek(first_d) WHEN 5 THEN first_d + 3 WHEN 6 THEN first_d + 2 ELSE first_d + 1 END AS read_d
FROM (SELECT policy, trim(t.ticket_id) AS ticket_id, min(as_of) AS first_d
      FROM p1, unnest(string_split(unread_tickets, ',')) t(ticket_id)
      WHERE rule_id = 'HOLD_TICKET_UNREAD' AND unread_tickets IS NOT NULL GROUP BY ALL)
"""


def gather_decisions(con, ds, comps, workers):
    """Two passes. Pass 1: nobody reads, which gives the first morning each vague ticket pauses an account
    (a read only removes pauses, so this day is the same as in the real flow). Pass 2: Marcus reads each
    ticket on the next working morning after that, and the account resumes; every send the 08:00 run queues
    is then re-checked at the 17:00 release (engine.release_check) and dropped if a receipt or a new hold covers it."""
    eng, err = _try_import("engine")
    if eng is None or not hasattr(eng, "decide"):
        comps.append(("B_decisions", "missing", err or "engine.decide not found"))
        empty(con, "f_tool_dec", DEC_EMPTY)
        return None
    import multiprocessing as mp
    with OutGuard(), mp.get_context("spawn").Pool(workers) as pool:
        res1 = pool.map(_decide_worker, [(pol, d, None, False) for pol in MODES for d in ds], chunksize=4)
        f1 = [r for r, e in res1 if r is not None]
        p1 = pd.concat(f1, ignore_index=True) if f1 else pd.DataFrame(columns=["policy"] + DEC_COLS)
        if "unread_tickets" not in p1.columns:
            p1["unread_tickets"] = None
        p1 = p1[["policy", "as_of", "rule_id", "unread_tickets"]].astype({"unread_tickets": object})
        p1["as_of"] = pd.to_datetime(p1.as_of).dt.date
        m = duckdb.connect()
        m.register("p1", p1)
        rd = m.execute(READ_SQL).df()
        reads = {pol: {r.ticket_id: str(r.read_d)[:10] for r in rd[rd.policy == pol].itertuples()} for pol in MODES}
        jobs = [(pol, d, reads[pol], True) for pol in MODES for d in ds]
        res = pool.map(_decide_worker, jobs, chunksize=4)
    frames = [r for r, e in res if r is not None]
    fails = [e for r, e in res if e]
    if not frames:
        comps.append(("B_decisions", "missing", f"engine.decide failed on every day; first: {fails[:1]}"))
        empty(con, "f_tool_dec", DEC_EMPTY)
        return eng
    df = pd.concat(frames, ignore_index=True)
    for c in DEC_COLS:
        if c not in df.columns:
            df[c] = None
    df["as_of"] = pd.to_datetime(df.as_of).dt.date
    df = df[["policy"] + DEC_COLS].astype({"outcome": str, "rule_id": str, "stage": str, "reason": str, "owner": str,
                                            "unread_tickets": object})
    load_df(con, "f_tool_dec", df)
    df.to_parquet(OUT / "eval_tool_decisions_raw.parquet", index=False)
    comps.append(("B_decisions", "tool", f"engine.decide per day, modes {list(MODES.values())}, "
                                         f"{len(jobs) - len(fails)} of {len(jobs)} day-runs, two passes "
                                         f"(vague tickets read the next working morning: {sum(len(x) for x in reads.values())})"
                                         + (f"; failures e.g. {fails[0]}" if fails else "")))
    return eng


def gather_signals(con, comps):
    p = OUT / "ticket_signals.parquet"
    if p.exists():
        df = pd.read_parquet(p)
        rows = []
        if "rule_signal" in df.columns:
            rows.append(pd.DataFrame({"ticket_id": df.ticket_id, "method": "rules", "signal": df.rule_signal}))
        if "llm_signal" in df.columns:
            x = df[df.llm_signal.notna()]
            rows.append(pd.DataFrame({"ticket_id": x.ticket_id, "method": "llm", "signal": x.llm_signal}))
        rows.append(pd.DataFrame({"ticket_id": df.ticket_id, "method": "combined (as used)", "signal": df.signal}))
        long = pd.concat(rows, ignore_index=True).astype(str)
        load_df(con, "f_signals", long)
        comps.append(("B_ticket_signals", "tool", "ticket_signals.parquet: rule_signal, llm_signal (build-time cache), signal"))
    else:
        comps.append(("B_ticket_signals", "missing", "tool/build/out/ticket_signals.parquet not found"))
        empty(con, "f_signals", "ticket_id VARCHAR, signal VARCHAR, method VARCHAR")


def gather_drafts(con, comps):
    p = OUT / "drafts.parquet"
    if p.exists():
        df = pd.read_parquet(p)
        keep = [c for c in ("as_of", "invoice_id", "template_id", "tone_pass", "ai_used", "tone_flags") if c in df.columns]
        df = df[keep].copy()
        if "tone_flags" in df.columns:
            df["tone_flags"] = df.tone_flags.astype(str)
        load_df(con, "f_drafts", df)
        comps.append(("D_drafts", "tool", f"drafts.parquet, {len(df)} rows"))
    else:
        comps.append(("D_drafts", "missing", "tool/build/out/drafts.parquet not found"))
        empty(con, "f_drafts", "as_of DATE, invoice_id VARCHAR, template_id VARCHAR, tone_pass BOOLEAN, ai_used BOOLEAN, tone_flags VARCHAR")


def _template_sections(path):
    text = path.read_text()
    for sec in re.split(r"^## ", text, flags=re.M)[1:]:
        title = sec.splitlines()[0].strip()
        m = re.search(r"\*\*Subject:\*\*\s*(.+)", sec)
        if not m:
            continue
        body = sec[m.end():].split("\n---")[0].strip()
        yield title, m.group(1).strip(), body


def _fill(s, ctx_vals):
    return re.sub(r"\{\{(\w+)\}\}", lambda m: str(ctx_vals.get(m.group(1), m.group(0))), s)


def gather_tone(con, comps):
    tone, err = _try_import("tone")
    rows = []
    if tone is None or not hasattr(tone, "check"):
        comps.append(("D_tone", "missing", err or "tone.check not found"))
        empty(con, "f_tone", "kind VARCHAR, case_id VARCHAR, expected VARCHAR, passed BOOLEAN, flags VARCHAR")
        return
    inv = {"invoice_id": "INV-25469", "amount": 5100.0, "due_date": "2026-07-12", "issue_date": "2026-06-12",
           "days_past_due": 111}
    ctx = {"invoices": [inv], "customer_names": ["Fairbanks Legal", "Kingsway Engineering Group"],
           "expected_first_name": "Sam"}
    vals = {"invoice_number": "INV-25469", "first_name": "Sam", "amount": "$5,100.00", "due_date": "July 12, 2026",
            "company": "Kingsway Engineering Group", "payment_link": "https://pay.ledgerline.com/INV-25469",
            "sender_name": "Marcus", "agent_name": "Marcus", "days": "111"}

    def run(kind, cid, expected, subj, body):
        flags = tone.check(subj, body, ctx)
        rows.append({"kind": kind, "case_id": cid, "expected": expected, "passed": not flags,
                     "flags": "; ".join(str(f) for f in flags)})

    # original templates: day 21 should pass; day 45, day 7 boilerplate kept as data; courtesy and card macro have stale facts
    exp = {"Courtesy reminder, 5 days before due": "block", "First reminder, 7 days past due": "pass",
           "Second reminder, 21 days past due": "pass", "Final reminder, 45 days past due": "block"}
    # each original template is checked against a record at its own step (day count in the text must match)
    step_days = {"Courtesy reminder, 5 days before due": -5, "First reminder, 7 days past due": 7,
                 "Second reminder, 21 days past due": 21, "Final reminder, 45 days past due": 45}
    for title, s, b in _template_sections(DATA_ROOM_TEMPLATES / "collections.md"):
        ctx["invoices"] = [{**inv, "days_past_due": step_days.get(title, 111)}]
        vals["days"] = str(step_days.get(title, 111))
        run("1 original template", title, exp.get(title, "pass"), _fill(s, vals), _fill(b, vals))
    ctx["invoices"] = [inv]
    for title, s, b in _template_sections(DATA_ROOM_TEMPLATES / "support_macro.md"):
        if "card" in title.lower() and "fail" in title.lower():
            run("1 original template", "Support macro: " + title, "block", _fill(s, vals), _fill(b, vals))
    adv = pd.read_csv(LABELS / "adversarial_drafts.csv")
    for r in adv.itertuples():
        run("3 adversarial draft", r.case_id, r.expected, r.subject, r.body)
    load_df(con, "f_tone", pd.DataFrame(rows))
    comps.append(("D_tone", "tool", f"tone.check on {len(rows)} texts"))


def gather_synthetic(con, eng, comps):
    """Labelled synthetic cases (tool/fixtures/synthetic/cases.csv). Never mixed into real metrics.
    SYN-4 runs through B for real: engine.decide on 2026-10-31 with one synthetic action-log row saying the
    reminder went out yesterday. SYN-1 (reissued invoice) and SYN-3 (payment plan) also run through B with one
    synthetic action-log row each: invoice_replaced on the day-21 invoice, account_held "payment plan" on its
    customer (COO, 2026-12-04). SYN-2 is also checked on real records in SQL (query card_retry_check)."""
    cases = pd.read_csv(SYNTH)
    cases["tool_outcome"] = None
    rules_txt = (TOOL / "collections" / "rules.yaml").read_text().lower() if (TOOL / "collections" / "rules.yaml").exists() else ""
    ran = []
    if eng is not None:
        con2 = core_views.connect()
        try:
            d = dt.date(2026, 10, 31)
            empty_log = pd.DataFrame({c: pd.Series(dtype=str) for c in ("ts", "invoice_id", "action", "user", "note")})
            base = eng.decide(d, con2, alog=empty_log, ticket_mode="rules", ai_reader=False)
            pick = base[base.rule_id.isin(["SEND_STAGE_7", "SEND_STAGE_21", "SEND_FAILED_CARD"])].invoice_id
            if len(pick):
                inv = pick.iloc[0]
                log_row = pd.DataFrame({"ts": [str(d - dt.timedelta(1)) + " 09:00:00"], "invoice_id": [inv],
                                        "action": ["approved"], "user": ["SYNTHETIC"], "note": ["SYN-4 synthetic"]})
                r = eng.decide(d, con2, alog=log_row, ticket_mode="rules", ai_reader=False)
                out = r[r.invoice_id == inv]
                i = cases.index[cases.case_id == "SYN-4"][0]
                cases.at[i, "tool_outcome"] = f"{out.outcome.iloc[0]}" if len(out) else "missing"
                cases.at[i, "note"] = (f"{cases.at[i, 'note']} | ran on real {inv} with one synthetic action-log row; "
                                       f"rule {out.rule_id.iloc[0] if len(out) else '-'}")
                ran.append("SYN-4")
            empty_plans = pd.DataFrame(columns=getattr(eng, "PLAN_COLS", ["customer_id", "instalment_due_date", "amount"]))
            sib = base.merge(base[["customer_id", "invoice_id"]].rename(columns={"invoice_id": "sib"}), on="customer_id")
            sib = sib[(sib.invoice_id != sib.sib) & sib.rule_id.isin(["SEND_STAGE_21", "SEND_STAGE_7"])].sort_values(["invoice_id", "sib"])
            if len(sib) and "NO_ACTION_REPLACED" in rules_txt.upper():
                old, new = sib.iloc[0].invoice_id, sib.iloc[0].sib
                row = pd.DataFrame({"ts": [f"{d} 09:00:00"], "invoice_id": [old], "action": ["invoice_replaced"], "user": ["SYNTHETIC"],
                                    "note": ["SYN-1 synthetic"], "item_key": [f"replace:{old}:{new}"]})
                r = eng.decide(d, con2, alog=row, ticket_mode="rules", plans=empty_plans, ai_reader=False)
                out = r[r.invoice_id == old]
                i = cases.index[cases.case_id == "SYN-1"][0]
                cases.at[i, "tool_outcome"] = out.outcome.iloc[0]
                cases.at[i, "note"] = (f"{cases.at[i, 'note']} | ran on real {old} marked replaced by {new} (one synthetic "
                                       f"action-log row); rule {out.rule_id.iloc[0]}")
                ran.append("SYN-1")
            pick = base[base.rule_id.isin(["SEND_STAGE_21", "SEND_STAGE_7"])]
            if len(pick) and "HOLD_PAYMENT_PLAN" in rules_txt.upper():
                inv, cust = pick.iloc[0].invoice_id, pick.iloc[0].customer_id
                row = pd.DataFrame({"ts": [f"{d} 09:00:00"], "invoice_id": [inv], "action": ["account_held"], "user": ["SYNTHETIC"],
                                    "note": ["payment plan"], "item_key": [f"account:{cust}"]})
                r = eng.decide(d, con2, alog=row, ticket_mode="rules", plans=empty_plans, ai_reader=False)
                out = r[r.invoice_id == inv]
                i = cases.index[cases.case_id == "SYN-3"][0]
                cases.at[i, "tool_outcome"] = out.outcome.iloc[0]
                cases.at[i, "note"] = (f"{cases.at[i, 'note']} | ran on real {inv} with its account held \"payment plan\" "
                                       f"(one synthetic action-log row); rule {out.rule_id.iloc[0]}")
                ran.append("SYN-3")
        except Exception as e:  # noqa: BLE001
            comps.append(("B_synthetic", "missing", f"SYN-4 failed: {type(e).__name__}: {e}"))
        finally:
            con2.close()
    for cid in ("SYN-1", "SYN-3"):
        i = cases.index[cases.case_id == cid][0]
        if cid not in ran:
            cases.at[i, "tool_outcome"] = "no rule"
    cases["tool_outcome"] = cases.tool_outcome.astype("string")
    load_df(con, "f_synthetic", cases)
    comps.append(("B_synthetic", "tool" if ran else "missing", f"ran through engine.decide: {ran or 'none'}"))


def gather_labels(con):
    lab = pd.read_csv(LABELS / "tickets_labeled.csv", parse_dates=["created_at"])
    load_df(con, "f_labels", lab)
    k = con.execute("SELECT customer_id FROM raw.finance_invoices WHERE invoice_id = ?", [KINGSWAY]).fetchall()[0][0]
    rows = []
    for pid, inv, band in LIVE_TRUTH:
        rd = con.execute("SELECT received_date FROM raw.finance_payments WHERE payment_id = ?", [pid]).fetchall()[0][0]
        cust = (con.execute("SELECT customer_id FROM raw.finance_invoices WHERE invoice_id = ?", [inv]).fetchall()[0][0]
                if inv else k)
        rows.append({"payment_id": pid, "expected_invoice_id": inv, "invoice_id": inv, "customer_id": cust,
                     "expected_band": band, "received_date": rd})
    load_df(con, "f_live_truth", pd.DataFrame(rows))


# ------------------------------------------------------------------ SQL runner and report

def run_sql(con):
    text = SQL.read_text()
    results = {}
    for kind, name, body in re.findall(r"^-- @(setup|query) (\S+)\n(.*?)(?=^-- @(?:setup|query) |\Z)", text, re.M | re.S):
        if kind == "setup":
            try:
                con.execute(body)
            except Exception as e:
                raise RuntimeError(f"setup {name} failed: {e}") from e
            continue
        try:
            df = con.execute(body).df()
        except Exception as e:
            raise RuntimeError(f"query {name} failed: {e}") from e
        results[name] = df
        load_df(con, f"eval_{name}", df)
        df.to_parquet(OUT / f"eval_{name}.parquet", index=False)
    return results


def md(df: pd.DataFrame, maxrows=60) -> str:
    if df is None or df.empty:
        return "_(no rows)_\n"
    d = df.head(maxrows).copy()
    for c in d.columns:
        if str(d[c].dtype).startswith("datetime"):
            d[c] = d[c].dt.strftime("%Y-%m-%d")
        d[c] = d[c].map(lambda v: "" if v is None or (isinstance(v, float) and pd.isna(v)) else
                        (f"{v:,.0f}" if isinstance(v, float) and float(v).is_integer() and abs(v) >= 1000 else str(v)))
        d[c] = d[c].str.replace("|", "/", regex=False).str.replace("\n", " ", regex=False)
    out = "| " + " | ".join(d.columns) + " |\n|" + "---|" * len(d.columns) + "\n"
    out += "".join("| " + " | ".join(r) + " |\n" for r in d.astype(str).values.tolist())
    if len(df) > maxrows:
        out += f"\n_{len(df) - maxrows} more rows in the parquet file._\n"
    return out


def write_doc(R, args, elapsed):
    from report import render, render_appendix  # tool/eval/report.py, text only
    doc = Path(args.doc_dir) / DOC.name if args.doc_dir else DOC
    doc.parent.mkdir(parents=True, exist_ok=True)
    doc.write_text(render(R, md, args, elapsed, LOG))
    doc.with_name("EVALUATION_APPENDIX.md").write_text(render_appendix(R, md, args, elapsed, LOG))
    return doc


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--start", default="2026-07-01")
    ap.add_argument("--end", default="2026-10-31")
    ap.add_argument("--bt-start", default="2022-01-01", help="matching backtest window start")
    ap.add_argument("--bt-end", default="2026-10-31")
    ap.add_argument("--rerun-backtest", action="store_true", help="rerun C's matching backtest instead of reading its saved parquet")
    ap.add_argument("--sql-only", action="store_true", help="skip calling the tool; rerun the SQL on the inputs saved by the last full run")
    ap.add_argument("--workers", type=int, default=8, help="processes for the B replay")
    ap.add_argument("--doc-dir", default=None, help="write EVALUATION.md and the appendix here instead of docs/ "
                    "(run.sh's first-run job uses build/, so a fresh clone's tracked docs stay as committed)")
    args = ap.parse_args(argv)
    t0 = time.time()
    OUT.mkdir(parents=True, exist_ok=True)
    ds = days(args.start, args.end)
    con = core_views.connect()  # read only
    comps: list[tuple] = []
    log(f"replay {args.start} to {args.end}: {len(ds)} days")
    if args.sql_only:
        for t in INPUT_TABLES:
            con.execute(f"CREATE OR REPLACE TEMP TABLE {t} AS SELECT * FROM read_parquet('{INPUTS / (t + '.parquet')}')")
        comps = [tuple(x) for x in con.execute("SELECT * FROM f_components").fetchall()]
        gather_labels(con)  # labels are cheap and may have been edited
        log("--sql-only: reused gathered inputs from build/out/eval_inputs")
        return finish(con, args, t0)
    gather_state(con, ds)
    log(f"invoice_state loaded ({time.time() - t0:.0f}s)")
    gather_labels(con)
    gather_matching(con, ds, comps, args.bt_start, args.bt_end, args.rerun_backtest, args.workers)
    log(f"matching done ({time.time() - t0:.0f}s)")
    eng = gather_decisions(con, ds, comps, args.workers)
    log(f"decisions done ({time.time() - t0:.0f}s)")
    gather_signals(con, comps)
    gather_drafts(con, comps)
    gather_tone(con, comps)
    gather_synthetic(con, eng, comps)
    load_df(con, "f_components", pd.DataFrame(comps, columns=["component", "source", "detail"]))
    INPUTS.mkdir(parents=True, exist_ok=True)
    for t in INPUT_TABLES:
        con.execute(f"COPY {t} TO '{INPUTS / (t + '.parquet')}' (FORMAT parquet)")
    for c in comps:
        log(f"  {c[0]:18s} {c[1]:8s} {c[2]}")
    return finish(con, args, t0)


def load_cfg(con):
    """The engine's config values the SQL needs (call routing, morning cut-off), as TEMP table f_cfg."""
    import yaml  # noqa: PLC0415
    cfg = yaml.safe_load((TOOL / "collections" / "config.yaml").read_text())
    rows = [(k, float(cfg.get(k, dflt))) for k, dflt in (("call_to_dana_min_amount", 5000), ("call_to_email_below_amount", 1000),
                                                         ("morning_cutoff_hour", 8), ("release_hour", 17))]
    load_df(con, "f_cfg", pd.DataFrame(rows, columns=["name", "value"]))


def finish(con, args, t0):
    load_cfg(con)
    R = run_sql(con)
    elapsed = time.time() - t0
    doc = write_doc(R, args, elapsed)
    h = R["headline"]
    print(h.to_string(index=False))
    log(f"wrote {doc} and {len(R)} eval_*.parquet in {elapsed:.0f}s")
    con.close()


if __name__ == "__main__":
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    main()
