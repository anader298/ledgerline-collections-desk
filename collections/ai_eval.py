"""Does an AI sentence beat the plain template? Measure before using it.

    .venv/bin/python -I tool/collections/ai_eval.py make  --as-of 2026-10-31   # needs AI enabled
    .venv/bin/python -I tool/collections/ai_eval.py score                      # after a person picks

`make` renders each customer draft twice (template only, template plus the AI
sentence), runs both through the tone guard, and writes a blind A/B sheet:
  tool/build/out/ai_ab_sheet.md     pairs in random order, labelled A and B
  tool/build/out/ai_ab_key.parquet  which side is AI (do not show the reviewer)
  tool/build/out/ai_ab_picks.csv    pair_id,pick  -> Marcus or Dana fills pick with A, B or same
`score` joins picks to the key in DuckDB and writes ai_eval_summary.parquet:
per template, pairs judged, AI wins, template wins, ties, AI guard failures.

drafting.py uses AI for a template only when this summary shows AI won more
than half of at least 10 judged pairs with no guard failure. With no summary
(the state today: no API key), AI is never used and the templates are the
product.
"""
from __future__ import annotations

import argparse
import hashlib
import sys
from pathlib import Path

import duckdb
import pandas as pd

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import drafting  # noqa: E402
import llm  # noqa: E402

OUT = drafting.OUT
SUMMARY = drafting.AI_SUMMARY
MIN_PAIRS = 10

SUMMARY_SQL = """
SELECT k.template_id,
  count(p.pick) AS judged,
  sum(CASE WHEN p.pick = k.ai_side THEN 1 ELSE 0 END) AS ai_wins,
  sum(CASE WHEN p.pick IN ('A','B') AND p.pick <> k.ai_side THEN 1 ELSE 0 END) AS template_wins,
  sum(CASE WHEN p.pick = 'same' THEN 1 ELSE 0 END) AS ties,
  sum(CASE WHEN NOT k.ai_tone_pass THEN 1 ELSE 0 END) AS ai_guard_failures,
  count(p.pick) >= $min AND sum(CASE WHEN p.pick = k.ai_side THEN 1 ELSE 0 END) * 2 > count(p.pick)
    AND sum(CASE WHEN NOT k.ai_tone_pass THEN 1 ELSE 0 END) = 0 AS ai_allowed
FROM read_parquet($key) k LEFT JOIN read_csv($picks, header = true, all_varchar = true) p USING (pair_id)
GROUP BY 1 ORDER BY 1
"""


def make(as_of):
    ok, why = llm.status()
    if not ok:
        (OUT / "ai_eval_status.md").write_text(
            f"# AI evaluation\n\nNot run: {why}. AI stays off; templates are the product.\n")
        print(f"AI evaluation not run: {why}")
        return
    plain, _, _ = drafting.build(as_of, ai_provider=lambda f, ids: None)
    sentences = {}

    def provider(facts, ids):
        s = llm.personal_sentence(facts, ids)
        sentences[ids[0]] = s
        return s

    ai, _, _ = drafting.build(as_of, ai_provider=provider)  # explicit provider: every template tried
    first = plain.drop_duplicates("draft_hash")
    rows, sheet = [], ["# Which email would you send? (blind: A and B are in random order)", ""]
    for r in first.itertuples():
        a = ai[ai.invoice_id == r.invoice_id].iloc[0]
        s = sentences.get(r.invoice_id)
        ai_body = drafting._insert_after_greeting(r.body, s) if s else None
        if not ai_body:
            continue
        pair_id = hashlib.sha256(r.draft_hash.encode()).hexdigest()[:8]
        ai_side = "A" if int(pair_id, 16) % 2 else "B"
        left, right = (ai_body, r.body) if ai_side == "A" else (r.body, ai_body)
        rows.append({"pair_id": pair_id, "invoice_id": r.invoice_id, "template_id": r.template_id,
                     "ai_side": ai_side, "ai_tone_pass": bool(a.ai_used), "ai_note": a.ai_note})
        sheet += [f"## Pair {pair_id}", "", "A:", "```", left.rstrip(), "```", "B:", "```", right.rstrip(), "```", ""]
    pd.DataFrame(rows).to_parquet(OUT / "ai_ab_key.parquet", index=False)
    (OUT / "ai_ab_sheet.md").write_text("\n".join(sheet))
    pd.DataFrame({"pair_id": [r["pair_id"] for r in rows], "pick": ""}).to_csv(OUT / "ai_ab_picks.csv", index=False)
    print(f"wrote {len(rows)} blind pairs to {OUT / 'ai_ab_sheet.md'}")


def score():
    df = duckdb.execute(SUMMARY_SQL, {"min": MIN_PAIRS, "key": str(OUT / "ai_ab_key.parquet"),
                                      "picks": str(OUT / "ai_ab_picks.csv")}).df()
    df.to_parquet(SUMMARY, index=False)
    print(df.to_string(index=False))


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("cmd", choices=["make", "score"])
    ap.add_argument("--as-of", default=str(drafting.AS_OF_DEFAULT))
    a = ap.parse_args()
    make(a.as_of) if a.cmd == "make" else score()
