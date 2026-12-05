"""Workstream C: match unapplied bank receipts to open invoices.

    import sys; sys.path.insert(0, "tool/collections")
    import matching
    cands = matching.match_candidates("2026-10-31")      # one row per (receipt, candidate)
    blocks = matching.customer_blocks("2026-10-31")      # customers B must not remind
    bt = matching.backtest_matching("2026-01-01", "2026-10-31")

Deterministic and transparent: features, fixed weights, rule-based bands.
No AI. Never writes to the ledger or to collections.duckdb; `main()` writes
Parquet to tool/build/out/.

Bands (per receipt; every candidate row of a receipt carries the receipt band):
  auto       memo names one open invoice and the amount agrees and the payer
             name matches that customer, or the payer name matches exactly one
             customer by name and exactly one open invoice of that customer has
             the exact amount. Method must agree, no other signal may
             contradict, and the memo must not name an invoice that is not open
             (W1, W2: those cap at suggest).
  suggest    one strong candidate that misses an auto condition (name only a
             truncation shared by several customers, combination of invoices,
             partial payment, memo with a different amount, amount only).
  ambiguous  two or more candidates of equal strength (same customer, two
             invoices of the same amount), or the customer is known but the
             amount fits nothing.
  none       no candidate at all.

Safety: every customer that appears on any candidate row, in any band, gets
block_customer_reminders = True until the receipt is applied (Maya: an
unmatched payment from the customer blocks every reminder to that customer).
"""
from __future__ import annotations

import argparse
import datetime as dt
import itertools
import re
import sys
from pathlib import Path

import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parent))
import core_views  # noqa: E402

AS_OF_DEFAULT = core_views.AS_OF_DEFAULT
OUT_DIR = Path(__file__).resolve().parents[1] / "build" / "out"
BANK_METHODS = ("ach", "wire", "check")

# Transparent weights. Score is their sum, capped at 100.
W = {
    "memo_id": 45,        # memo names this invoice
    "amount_exact": 30,   # receipt amount equals the invoice (or the group) amount
    "name_exact": 15,     # payer name equals customer name after normalising
    "name_prefix": 10,    # payer name is a truncation of the customer name
    "memo_hint": 5,       # a memo word equals the customer's first name word
    "method_match": 5,    # receipt method equals the invoice payment method
}
COMBO_MAX_INVOICES = 4    # largest group tried for a combined payment
COMBO_MAX_OPEN = 15       # skip combination search above this many open invoices
MEMO_STOP = {"inv", "invoice", "payment", "ledgerline", "subscription", "for", "ref", "re", "no", "and", "the"}

_ID_RE = re.compile(r"(?i)\binv(?:oice)?[\s#:.\-]*(\d{5})(?!\d)")
_NUM_RE = re.compile(r"(?<!\d)(\d{5})(?!\d)")


# ---------------------------------------------------------------- parsing

def norm_name(s) -> str:
    if s is None or (isinstance(s, float) and pd.isna(s)):
        return ""
    s = str(s).lower().replace("&", " and ").replace("+", " and ")
    s = re.sub(r"[^a-z0-9 ]", " ", s)
    return " ".join(s.split())


def parse_memo(memo) -> tuple[list[str], list[str]]:
    """Return (invoice ids named in the memo, name-hint words)."""
    if memo is None or (isinstance(memo, float) and pd.isna(memo)):
        return [], []
    m = str(memo)
    nums = _ID_RE.findall(m) + _NUM_RE.findall(m)
    ids = list(dict.fromkeys(f"INV-{n}" for n in nums))
    words = [w for w in norm_name(re.sub(r"\d", " ", m)).split() if w not in MEMO_STOP and len(w) > 1]
    return ids, words


def name_level(payer_norm: str, cust_norm: str) -> str | None:
    if not payer_norm or not cust_norm:
        return None
    if payer_norm == cust_norm:
        return "exact"
    p, c = payer_norm.split(), cust_norm.split()
    if len(p) < len(c) and c[: len(p)] == p:
        return "prefix"          # truncation, e.g. ABARA for Abara Consulting
    if len(c) < len(p) and p[: len(c)] == c:
        return "prefix"          # bank added a suffix
    return None


# ---------------------------------------------------------------- data access

# Open invoices plus the evidence used to tell equal-amount candidates apart. All arithmetic is in SQL.
_OPEN_SQL = """
SELECT {key} s.invoice_id, s.customer_id, s.customer_name, s.type, s.issue_date, s.due_date,
       s.service_period_months,
       CAST(s.issue_date + to_months(CAST(s.service_period_months AS INTEGER)) - INTERVAL 1 DAY AS DATE) AS service_end,
       s.amount, s.payment_method, s.status_asof, s.days_past_due,
       h.median_days_late_noncard AS payer_median_days_late,
       abs(s.days_past_due - coalesce(h.median_days_late_noncard, 0)) AS days_off_usual_timing,
       row_number() OVER (PARTITION BY {part} s.customer_id, s.amount ORDER BY s.due_date, s.invoice_id) AS age_rank_same_amount
FROM {src} s
LEFT JOIN {hist} h ON h.customer_id = s.customer_id
WHERE s.is_unpaid_ledger
"""


def open_invoices(as_of, con) -> pd.DataFrame:
    sql = _OPEN_SQL.format(key="", part="", src="core.invoice_state(CAST($d AS DATE))",
                           hist="core.customer_pay_history(CAST($d AS DATE))")
    return con.execute(sql, {"d": _d(as_of)}).df()


def open_invoices_many(dates, con) -> pd.DataFrame:
    """Same macros, many dates in one query (backtest speed)."""
    dates = sorted({_d(x) for x in dates})
    con.execute("CREATE OR REPLACE TEMP TABLE _bt_dates AS SELECT unnest(?::DATE[]) AS d", [dates])
    sql = _OPEN_SQL.format(key="x.d AS as_of_key,", part="x.d,",
                           src="_bt_dates x, core.invoice_state(x.d)",
                           hist="(SELECT y.d, c.* FROM _bt_dates y, core.customer_pay_history(y.d) c)")
    sql = sql.replace("h.customer_id = s.customer_id", "h.customer_id = s.customer_id AND h.d = x.d")
    return con.execute(sql).df()


def customers(con) -> pd.DataFrame:
    df = con.execute("SELECT customer_id, name AS customer_name, signup_date FROM raw.customers_customers").df()
    df["name_norm"] = df.customer_name.map(norm_name)
    df["first_word"] = df.name_norm.str.split().str[0]
    return df


def _d(x) -> dt.date:
    if isinstance(x, dt.datetime):
        return x.date()
    if isinstance(x, dt.date):
        return x
    if hasattr(x, "date"):
        return x.date()
    return dt.date.fromisoformat(str(x)[:10])


# ---------------------------------------------------------------- core matcher

def _payer_customers(payer_norm, hints, custs):
    """Customers named by the payer field (best level only), else by memo hint words."""
    lv = custs.name_norm.map(lambda c: name_level(payer_norm, c))
    exact = custs[lv == "exact"]
    if len(exact):
        return exact.customer_id.tolist(), "exact"
    pre = custs[lv == "prefix"]
    if len(pre):
        return pre.customer_id.tolist(), "prefix"
    if hints:
        h = custs[custs.first_word.isin(hints)]
        if len(h):
            return h.customer_id.tolist(), "memo_hint"
    return [], None


def _match_one(r, inv: pd.DataFrame, custs: pd.DataFrame):
    """Return (band, rows, notes) for one receipt. rows: list of dicts per candidate invoice."""
    amount = round(float(r["amount"]), 2)
    method = str(r["method"]).lower()
    payer_norm = norm_name(r["payer_name"])
    memo_ids, hints = parse_memo(r.get("memo"))
    as_of = _d(r["as_of"])
    custs = custs[custs.signup_date.isna() | (custs.signup_date <= pd.Timestamp(as_of))]
    pcust, plevel = _payer_customers(payer_norm, hints, custs)
    first_word = dict(zip(custs.customer_id, custs.first_word))
    inv = inv.assign(amt=inv.amount.round(2))
    by_id = inv.set_index("invoice_id", drop=False)
    notes = []

    def row(invr, kind, amount_ok, group=None, alloc=None):
        cid = invr["customer_id"]
        lvl = plevel if cid in pcust else None
        f = {
            "memo_id": invr["invoice_id"] in memo_ids,
            "amount_exact": bool(amount_ok),
            "name_exact": lvl == "exact",
            "name_prefix": lvl == "prefix",
            "memo_hint": bool(hints) and first_word.get(cid) in hints,
            "method_match": str(invr["payment_method"]).lower() == method,
        }
        score = min(100, sum(W[k] for k, v in f.items() if v))
        reasons = []
        if f["memo_id"]:
            reasons.append(f"memo names {invr['invoice_id']}")
        if f["amount_exact"]:
            reasons.append("amount equals invoice" if group is None else f"amount equals sum of {len(group)} invoices")
        elif alloc is not None and alloc < invr["amt"]:
            reasons.append(f"partial: receipt ${amount:,.0f} vs invoice ${invr['amt']:,.0f}")
        else:
            reasons.append(f"amount differs (${amount:,.0f} vs ${invr['amt']:,.0f})")
        if lvl == "exact":
            reasons.append("payer name matches customer")
        elif lvl == "prefix":
            reasons.append(f"payer name is a truncation ({len(pcust)} customer(s) share it)")
        elif lvl == "memo_hint":
            reasons.append("memo word matches customer name")
        elif lvl is None and payer_norm:
            reasons.append("payer name does not match this customer")
        if f["memo_hint"] and lvl != "memo_hint":
            reasons.append("memo word matches customer name")
        reasons.append("method agrees" if f["method_match"] else f"method differs ({method} vs {invr['payment_method']})")
        return {
            "invoice_id": invr["invoice_id"], "customer_id": cid, "customer_name": invr["customer_name"],
            "invoice_type": invr["type"], "invoice_amount": float(invr["amt"]), "invoice_due_date": invr["due_date"],
            "invoice_status_asof": invr["status_asof"], "match_kind": kind, "score": score,
            "match_group": ",".join(group) if group else None,
            "allocated_amount": float(alloc if alloc is not None else min(amount, invr["amt"])),
            "f_memo_id": f["memo_id"], "f_amount_exact": f["amount_exact"], "f_name": lvl,
            "f_method_match": f["method_match"], "reasons": "; ".join(reasons),
            # evidence to tell equal-amount candidates apart (computed in SQL, shown to Marcus)
            "invoice_issue_date": invr["issue_date"], "service_start": invr["issue_date"],
            "service_end": invr["service_end"], "invoice_days_past_due": invr["days_past_due"],
            "payer_median_days_late": invr["payer_median_days_late"],
            "days_off_usual_timing": invr["days_off_usual_timing"],
            "age_rank_same_amount": invr["age_rank_same_amount"],
            "evidence": (f"{invr['invoice_id']} {invr['type']}, service {_d(invr['issue_date'])} to "
                         f"{_d(invr['service_end'])}, due {_d(invr['due_date'])} "
                         f"({invr['days_past_due']} days past due on receipt date); "
                         f"{'oldest' if invr['age_rank_same_amount'] == 1 else 'number ' + str(invr['age_rank_same_amount'])}"
                         f" open invoice of this customer at this amount; payer's usual lateness "
                         + ("unknown" if pd.isna(invr["payer_median_days_late"])
                            else f"{invr['payer_median_days_late']:g} days, this invoice is "
                                 f"{invr['days_off_usual_timing']:g} days off it")),
        }

    def add_payer_rows(rows, hint_exact=False):
        """Review 2026-12-04: a memo number can name another customer's invoice (a typo, or a payment on someone
        else's behalf). The payer-name customer's own open invoices are always candidates too, so that payer gets
        no reminder while this receipt is unmatched (customer_blocks reads every candidate row)."""
        if plevel not in ("exact", "prefix"):
            if hint_exact and (contradict_hint := [c for c in pcust if c not in {x["customer_id"] for x in rows}]):
                # payer named by a memo word only: still show its exact-amount invoices, as before
                for _, o in inv[inv.customer_id.isin(contradict_hint) & (inv.amt == amount)].iterrows():
                    rows.append(row(o, "name_amount", True))
            return
        seen = {x["customer_id"] for x in rows}
        own = inv[inv.customer_id.isin(pcust) & ~inv.customer_id.isin(seen)]
        if len(own):
            notes.append(f"payer's own open invoices added as candidates ({len(own)})")
        for _, o in own.sort_values(["due_date", "invoice_id"]).iterrows():
            rows.append(row(o, "name_amount" if o["amt"] == amount else "name_only", o["amt"] == amount))

    # 1. Memo route
    memo_open = [i for i in memo_ids if i in by_id.index]
    memo_stale = [i for i in memo_ids if i not in by_id.index]
    for i in memo_stale:
        notes.append(f"memo names {i}, not open on {as_of}")
    if memo_open:
        rows = []
        if len(memo_open) == 1:
            m = by_id.loc[memo_open[0]]
            amt_ok = m["amt"] == amount
            rows.append(row(m, "memo_id", amt_ok))
            contradict = bool(pcust) and m["customer_id"] not in pcust
            if contradict:
                notes.append("payer name points to a different customer than the memo invoice")
                # every open invoice of the payer, exact-amount ones flagged (before 2026-12-04: exact amount only)
                add_payer_rows(rows, hint_exact=True)
            # W1: the payer name must match a customer; the memo alone never reaches auto.
            name_known = plevel in ("exact", "prefix")
            if amt_ok and not contradict and rows[0]["f_method_match"]:
                if name_known and not memo_stale:
                    return "auto", rows, notes
                if not name_known:
                    notes.append("payer name matches no customer; memo alone is capped at suggest")
                if memo_stale:
                    notes.append("memo also names an invoice that is not open; capped at suggest")
                return "suggest", rows, notes
            if not amt_ok:
                notes.append("memo invoice amount differs from receipt")
            return "suggest", rows, notes
        # several invoices named in the memo
        grp = by_id.loc[memo_open]
        total = round(float(grp.amt.sum()), 2)
        ok = total == amount
        for _, m in grp.iterrows():
            rows.append(row(m, "memo_id_group", ok, group=memo_open if ok else None, alloc=m["amt"] if ok else None))
        add_payer_rows(rows)
        notes.append(f"memo names {len(memo_open)} open invoices, total ${total:,.0f}")
        return ("suggest" if ok else "ambiguous"), rows, notes

    # 2. Name route
    if pcust:
        cinv = inv[inv.customer_id.isin(pcust)]
        exact = cinv[cinv.amt == amount]
        if len(exact) == 1:
            e = exact.iloc[0]
            rows = [row(e, "name_amount", True)]
            unique_cust = len(pcust) == 1 and plevel == "exact"
            if unique_cust and rows[0]["f_method_match"]:
                if not memo_stale:
                    return "auto", rows, notes
                # W2: memo named an invoice that is not open (paid or typo); could be a duplicate payment.
                notes.append("memo names an invoice that is not open; capped at suggest")
            if not unique_cust:
                notes.append(f"payer name fits {len(pcust)} customer(s) at level {plevel}; one has an invoice of this amount")
            return "suggest", rows, notes
        if len(exact) >= 2:
            notes.append(f"{len(exact)} open invoices of this payer have the exact amount")
            rows = [row(e, "name_amount", True) for _, e in exact.iterrows()]
            return "ambiguous", rows, notes
        # combined payment: subsets of one customer's open invoices
        combos = []
        for cid, g in cinv.groupby("customer_id"):
            if len(g) > COMBO_MAX_OPEN:
                notes.append(f"{cid} has {len(g)} open invoices; combination search skipped")
                continue
            recs = list(g.itertuples(index=False))
            for k in range(2, min(COMBO_MAX_INVOICES, len(recs)) + 1):
                for c in itertools.combinations(recs, k):
                    if round(sum(x.amt for x in c), 2) == amount:
                        combos.append([x.invoice_id for x in c])
        if combos:
            rows = []
            for c in combos:
                for i in c:
                    rows.append(row(by_id.loc[i], "combination", True, group=c, alloc=by_id.loc[i]["amt"]))
            notes.append(f"{len(combos)} combination(s) of open invoices sum to the receipt")
            return ("suggest" if len(combos) == 1 else "ambiguous"), rows, notes
        if len(cinv):
            bigger = cinv[cinv.amt > amount]
            if len(bigger) == 1 and len(cinv) == 1:
                notes.append("possible partial payment of the only open invoice")
                return "suggest", [row(bigger.iloc[0], "partial", False, alloc=amount)], notes
            notes.append("payer known, amount fits no open invoice or combination")
            return "ambiguous", [row(e, "name_only", False) for _, e in cinv.iterrows()], notes
        notes.append("payer known but has no open invoice (possible prepayment or overpayment)")
        return "none", [], notes

    # 3. Amount only (payer name and memo identify no customer)
    exact = inv[(inv.amt == amount)]
    if len(exact) == 1:
        notes.append("no name or memo match; amount only")
        return "suggest", [row(exact.iloc[0], "amount_only", True)], notes
    if len(exact) >= 2:
        notes.append(f"no name or memo match; {len(exact)} open invoices of this amount")
        return "ambiguous", [row(e, "amount_only", True) for _, e in exact.iterrows()], notes
    notes.append("no candidate")
    return "none", [], notes


def match_receipts(receipts: pd.DataFrame, invoices: pd.DataFrame, custs: pd.DataFrame,
                   invoices_by_date: dict | None = None) -> pd.DataFrame:
    """Pure function. receipts need payment_id, received_date, amount, method, payer_name, memo, as_of.
    invoices: open invoices at as_of (or pass invoices_by_date {date: frame})."""
    out = []
    for _, r in receipts.iterrows():
        inv = invoices_by_date[_d(r["as_of"])] if invoices_by_date is not None else invoices
        band, rows, notes = _match_one(r, inv, custs)
        base = {
            "as_of": _d(r["as_of"]), "payment_id": r["payment_id"], "received_date": _d(r["received_date"]),
            "receipt_amount": float(r["amount"]), "method": r["method"], "payer_name": r["payer_name"],
            "memo": None if pd.isna(r.get("memo")) else r.get("memo"), "band": band,
            "receipt_notes": "; ".join(notes), "n_candidates": len({x["invoice_id"] for x in rows}),
            "is_synthetic": bool(r.get("is_synthetic", False)),
        }
        if not rows:
            out.append({**base, "invoice_id": None, "customer_id": None, "customer_name": None, "score": 0,
                        "reasons": "; ".join(notes) or "no candidate", "rank": 1, "match_kind": None})
            continue
        rows = sorted(rows, key=lambda x: (-x["score"], str(x["invoice_due_date"]), x["invoice_id"]))
        for k, x in enumerate(rows, 1):
            out.append({**base, **x, "rank": k})
    df = pd.DataFrame(out)
    if df.empty:
        return df
    df["is_top"] = df["rank"] == 1
    df["block_customer_reminders"] = df.customer_id.notna()
    df["block_reason"] = df.apply(
        lambda x: (f"unapplied receipt {x.payment_id} ${x.receipt_amount:,.0f} received {x.received_date} "
                   f"may be this customer's ({x.band})") if x.customer_id else None, axis=1)
    df["invoice_paid_at_bank"] = (df.band == "auto") & df.is_top
    lead = ["as_of", "payment_id", "invoice_id", "score", "band", "reasons"]
    return df[lead + [c for c in df.columns if c not in lead]]


# ---------------------------------------------------------------- public API

def match_candidates(as_of=AS_OF_DEFAULT, con=None) -> pd.DataFrame:
    """Contract output: candidates for every receipt unapplied at as_of."""
    own = con is None
    con = con or core_views.connect()
    try:
        rec = core_views.unapplied_receipts(as_of, con)
        rec["as_of"] = _d(as_of)
        inv = open_invoices(as_of, con)
        return match_receipts(rec, inv, customers(con))
    finally:
        if own:
            con.close()


def customer_blocks(as_of=AS_OF_DEFAULT, con=None, cands: pd.DataFrame | None = None) -> pd.DataFrame:
    """One row per customer that must not get a reminder while a receipt that may be theirs is unapplied."""
    c = cands if cands is not None else match_candidates(as_of, con)
    c = c[c.block_customer_reminders]
    if c.empty:
        return pd.DataFrame(columns=["as_of", "customer_id", "customer_name", "block_customer_reminders",
                                     "payment_ids", "bands", "candidate_invoice_ids", "block_reason"])
    g = c.groupby(["as_of", "customer_id", "customer_name"], as_index=False).agg(
        payment_ids=("payment_id", lambda s: ",".join(sorted(set(s)))),
        bands=("band", lambda s: ",".join(sorted(set(s)))),
        candidate_invoice_ids=("invoice_id", lambda s: ",".join(sorted(set(s)))),
        block_reason=("block_reason", "first"))
    g["block_customer_reminders"] = True
    return g


def backtest_matching(start="2026-01-01", end="2026-10-31", con=None, methods=BANK_METHODS) -> pd.DataFrame:
    """Replay every historical bank receipt (true invoice known) as unapplied on its received_date.
    Returns one row per payment: band, top candidate, truth, correct, truth_in_candidates."""
    own = con is None
    con = con or core_views.connect()
    try:
        pay = con.execute(
            "SELECT payment_id, received_date, amount, method, payer_name, memo, invoice_id AS true_invoice_id "
            "FROM raw.finance_payments WHERE invoice_id IS NOT NULL AND received_date BETWEEN ? AND ? "
            "AND method IN (SELECT unnest(?::VARCHAR[])) ORDER BY received_date, payment_id",
            [_d(start), _d(end), list(methods)]).df()
        pay["as_of"] = pay.received_date.map(_d)
        allinv = open_invoices_many(pay.as_of.unique(), con)
        allinv["as_of_key"] = allinv.as_of_key.map(_d)
        by_date = {k: g.drop(columns="as_of_key") for k, g in allinv.groupby("as_of_key")}
        for d in pay.as_of.unique():
            by_date.setdefault(d, allinv.iloc[0:0].drop(columns="as_of_key"))
        cands = match_receipts(pay, None, customers(con), invoices_by_date=by_date)
        truth = dict(zip(pay.payment_id, pay.true_invoice_id))
        cands["true_invoice_id"] = cands.payment_id.map(truth)
        hit = cands.groupby("payment_id").apply(
            lambda g: (g.invoice_id == g.true_invoice_id).any(), include_groups=False).rename("truth_in_candidates")
        top = cands[cands.is_top].set_index("payment_id")
        res = pay.set_index("payment_id").join(top[["band", "invoice_id", "score", "match_kind", "reasons",
                                                    "receipt_notes", "n_candidates", "customer_name"]]).join(hit)
        res = res.rename(columns={"invoice_id": "top_invoice_id", "customer_name": "top_customer_name"})
        res["correct"] = res.top_invoice_id == res.true_invoice_id
        return res.reset_index()
    finally:
        if own:
            con.close()


SQL_FILE = Path(__file__).resolve().parents[1] / "sql" / "c_match_backtest.sql"
# Minutes per item Marcus spends (assumptions, stated in WORKLOG C). Lead set 3 and 8.
MINUTES = {"min_suggest": 3, "min_ambiguous": 8, "min_auto": 0.5}


def backtest_metrics(parquet: str | Path, start, end, minutes: dict | None = None) -> dict[str, pd.DataFrame]:
    """Run every saved query in tool/sql/c_match_backtest.sql in DuckDB. All math happens there."""
    import duckdb
    params = {"parquet": str(parquet), "start": str(_d(start)), "end": str(_d(end)), **(minutes or MINUTES)}
    text = SQL_FILE.read_text()
    out = {}
    con = duckdb.connect()
    try:
        for chunk in re.split(r"^-- @query ", text, flags=re.M)[1:]:
            name, sql = chunk.split("\n", 1)
            used = {k: v for k, v in params.items() if f"${k}" in sql}
            out[name.strip()] = con.execute(sql, used).df()
    finally:
        con.close()
    return out


def main(argv=None):
    ap = argparse.ArgumentParser(description="Workstream C: match unapplied receipts, write Parquet.")
    ap.add_argument("--as-of", default=str(AS_OF_DEFAULT))
    ap.add_argument("--backtest", action="store_true", help="also run the 2026 backtest")
    ap.add_argument("--bt-start", default="2026-01-01")
    ap.add_argument("--bt-end", default=None)
    ap.add_argument("--bt-file", default="match_backtest.parquet")
    a = ap.parse_args(argv)
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    con = core_views.connect()
    try:
        c = match_candidates(a.as_of, con)
        c.to_parquet(OUT_DIR / "match_candidates.parquet", index=False)
        b = customer_blocks(a.as_of, cands=c)
        b.to_parquet(OUT_DIR / "receipt_blocks.parquet", index=False)
        pd.set_option("display.width", 220)
        print(c[["payment_id", "invoice_id", "customer_name", "score", "band", "rank"]].to_string(index=False))
        print(f"\nblocked customers: {len(b)}")
        if a.backtest:
            end = a.bt_end or a.as_of
            bt = backtest_matching(a.bt_start, end, con)
            p = OUT_DIR / a.bt_file
            bt.to_parquet(p, index=False)
            for name, df in backtest_metrics(p, a.bt_start, end).items():
                print(f"\n== {name}\n{df.to_string(index=False)}")
    finally:
        con.close()


if __name__ == "__main__":
    main()
