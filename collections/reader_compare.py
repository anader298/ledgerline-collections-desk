"""Rules-only vs LLM ticket reading, compared where it matters: the decision.

    python tool/collections/reader_compare.py --start 2026-07-01 --end 2026-10-31 [--step 1]
    python tool/collections/reader_compare.py --fallback-replay   # rules-only before/after the unclassified fallback

For every day it runs engine.decide twice (ticket_reader=rules and =auto, i.e.
the build-time LLM cache) and keeps the invoices whose outcome differs. Writes
tool/build/out/reader_comparison.parquet and prints the summary. All counts are
DuckDB queries. The action log is treated as empty so both runs see the same
history (every day re-evaluates from "no reminder sent").
"""
from __future__ import annotations

import argparse
import datetime as dt
import sys
from pathlib import Path

import duckdb
import pandas as pd

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import core_views  # noqa: E402
import engine  # noqa: E402
import ticket_signals as ts  # noqa: E402

EMPTY_LOG = pd.DataFrame({"ts": pd.Series(dtype=str), "invoice_id": pd.Series(dtype=str),
                          "action": pd.Series(dtype=str), "user": pd.Series(dtype=str), "note": pd.Series(dtype=str)})

SUMMARY_SQL = """
SELECT CASE WHEN rules_outcome = 'send' THEN 'rules send, LLM does not'
            WHEN llm_outcome = 'send' THEN 'LLM sends, rules do not'
            ELSE 'both non-send, different rule' END AS kind,
       count(DISTINCT invoice_id) AS invoices, count(*) AS invoice_days,
       string_agg(DISTINCT invoice_id || ' ' || llm_rule || ' vs ' || rules_rule, '; ') AS examples
FROM c GROUP BY 1 ORDER BY 1
"""


def compare(start: dt.date, end: dt.date, step: int = 1) -> pd.DataFrame:
    con = core_views.connect()
    cfg = engine.load_config()
    rows = []
    d = start
    while d <= end:
        a = engine.decide(d, con, cfg, signals=ts.ticket_signals(d, con, mode=ts.EVAL_MODE, cfg=cfg), alog=EMPTY_LOG,
                           ai_reader=False)
        r = engine.decide(d, con, cfg, signals=ts.ticket_signals(d, con, mode="rules", cfg=cfg), alog=EMPTY_LOG,
                           ai_reader=False)
        m = duckdb.connect()
        m.register("a", a)
        m.register("r", r)
        rows.append(m.execute("""
            SELECT a.as_of, a.invoice_id, a.customer_name, a.amount,
                   a.outcome AS llm_outcome, a.rule_id AS llm_rule, a.reason AS llm_reason,
                   r.outcome AS rules_outcome, r.rule_id AS rules_rule, r.reason AS rules_reason
            FROM a JOIN r USING (invoice_id) WHERE a.rule_id <> r.rule_id""").df())
        d += dt.timedelta(days=step)
    con.close()
    return pd.concat(rows, ignore_index=True) if rows else pd.DataFrame()


# ---------------------------------------------------------------- rules-only fallback replay (review B)
VARIANTS = {  # name: (ticket mode, rules_unclassified_review)
    "llm_cached": ("eval_cached", False),
    "rules_before": ("rules", False),
    "rules_after": ("rules", True),
}

FALLBACK_SQL = {
    # average items per calendar day, as the daily screen would show them (empty log: an item stays until its stage passes)
    "standing_per_day": """
        SELECT variant, count(DISTINCT as_of) AS days,
               round(count(*) FILTER (WHERE outcome = 'send') / count(DISTINCT as_of), 2) AS sends,
               round(count(*) FILTER (WHERE outcome = 'hold') / count(DISTINCT as_of), 2) AS holds,
               round(count(*) FILTER (WHERE outcome = 'human_review') / count(DISTINCT as_of), 2) AS reviews,
               round(count(*) FILTER (WHERE outcome = 'human_review' AND queue = 'marcus') / count(DISTINCT as_of), 2) AS marcus_reviews,
               round(count(*) FILTER (WHERE rule_id = 'HOLD_TICKET_UNREAD') / count(DISTINCT as_of), 2) AS ticket_reviews
        FROM x GROUP BY 1 ORDER BY 1""",
    # new work: each (invoice, outcome, rule, stage) counted once, on the first day it appears; this is what
    # Marcus handles once a working action log clears an item after he acts on it
    "new_items": """
        WITH f AS (SELECT variant, invoice_id, outcome, rule_id, stage, queue, min(as_of) AS first_day
                   FROM x GROUP BY ALL),
        n AS (SELECT variant, count(DISTINCT as_of) AS days FROM x GROUP BY 1)
        SELECT f.variant, any_value(n.days) AS days,
               count(*) FILTER (WHERE outcome = 'send') AS new_sends,
               count(*) FILTER (WHERE outcome = 'hold') AS new_holds,
               count(*) FILTER (WHERE outcome = 'human_review' AND queue = 'marcus') AS new_marcus_reviews,
               count(*) FILTER (WHERE rule_id = 'HOLD_TICKET_UNREAD' AND queue = 'marcus') AS new_marcus_ticket_reviews,
               round(count(*) FILTER (WHERE outcome = 'human_review' AND queue = 'marcus') / any_value(n.days), 2) AS marcus_reviews_per_day,
               round(7.0 * count(*) FILTER (WHERE rule_id = 'HOLD_TICKET_UNREAD' AND queue = 'marcus') / any_value(n.days), 2) AS ticket_reviews_per_week,
               round(7.0 * 5 * count(*) FILTER (WHERE rule_id = 'HOLD_TICKET_UNREAD' AND queue = 'marcus') / any_value(n.days), 1) AS ticket_review_minutes_per_week_at_5
        FROM f JOIN n USING (variant) GROUP BY 1 ORDER BY 1""",
    # busiest days for new Marcus ticket reviews
    "max_day": """
        WITH f AS (SELECT variant, invoice_id, rule_id, stage, queue, min(as_of) AS first_day FROM x
                   WHERE rule_id = 'HOLD_TICKET_UNREAD' AND queue = 'marcus' GROUP BY ALL)
        SELECT variant, max(k) AS max_new_ticket_reviews_one_day, count(*) AS days_with_any
        FROM (SELECT variant, first_day, count(*) AS k FROM f GROUP BY ALL) GROUP BY 1 ORDER BY 1""",
    # complaint chases: the rules variant sends on a day the cached LLM labels do not
    "complaint_chases": """
        SELECT r.variant, count(DISTINCT r.invoice_id) AS invoices, count(*) AS invoice_days,
               count(DISTINCT r.invoice_id || r.stage) AS invoice_stages,
               string_agg(DISTINCT r.invoice_id, ',' ORDER BY r.invoice_id) AS invoice_ids
        FROM x r JOIN x l ON l.variant = 'llm_cached' AND l.as_of = r.as_of AND l.invoice_id = r.invoice_id
        WHERE r.variant <> 'llm_cached' AND r.outcome = 'send' AND l.outcome <> 'send'
        GROUP BY 1 ORDER BY 1""",
    # the reverse: rules variant does not send where the LLM labels do
    "extra_stops": """
        SELECT r.variant, count(DISTINCT r.invoice_id) AS invoices, count(*) AS invoice_days, any_value(r.rule_id) AS example_rule
        FROM x r JOIN x l ON l.variant = 'llm_cached' AND l.as_of = r.as_of AND l.invoice_id = r.invoice_id
        WHERE r.variant <> 'llm_cached' AND r.outcome <> 'send' AND l.outcome = 'send'
        GROUP BY 1 ORDER BY 1""",
}


def fallback_replay(start: dt.date, end: dt.date, step: int = 1) -> pd.DataFrame:
    con = core_views.connect()
    base = engine.load_config()
    base["sends_enabled"] = True
    keep = ["as_of", "invoice_id", "outcome", "rule_id", "stage", "queue", "is_top50", "customer_name", "amount"]
    rows = []
    d = start
    while d <= end:
        for name, (mode, fb) in VARIANTS.items():
            cfg = dict(base, rules_unclassified_review=fb)
            dec = engine.decide(d, con, cfg, signals=ts.ticket_signals(d, con, mode=mode, cfg=cfg), alog=EMPTY_LOG,
                                 ai_reader=False)
            rows.append(dec[keep].assign(variant=name))
        d += dt.timedelta(days=step)
    con.close()
    return pd.concat(rows, ignore_index=True)


def fallback_summary(x: pd.DataFrame) -> dict:
    m = duckdb.connect()
    m.register("x", x)
    return {k: m.execute(q).df() for k, q in FALLBACK_SQL.items()}


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("--start", default="2026-07-01")
    ap.add_argument("--end", default="2026-10-31")
    ap.add_argument("--step", type=int, default=1)
    ap.add_argument("--fallback-replay", action="store_true")
    a = ap.parse_args(argv)
    if a.fallback_replay:
        x = fallback_replay(dt.date.fromisoformat(a.start), dt.date.fromisoformat(a.end), a.step)
        x.to_parquet(engine.OUT / "rules_fallback_replay.parquet", index=False)
        pd.set_option("display.width", 250)
        pd.set_option("display.max_colwidth", 200)
        for k, v in fallback_summary(x).items():
            print(f"-- {k}")
            print(v.to_string(index=False))
        return
    c = compare(dt.date.fromisoformat(a.start), dt.date.fromisoformat(a.end), a.step)
    out = engine.OUT / "reader_comparison.parquet"
    c.to_parquet(out, index=False)
    m = duckdb.connect()
    m.register("c", c)
    pd.set_option("display.width", 250)
    pd.set_option("display.max_colwidth", 400)
    print(m.execute(SUMMARY_SQL).df().to_string(index=False))


if __name__ == "__main__":
    main()
