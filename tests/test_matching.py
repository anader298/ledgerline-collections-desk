"""Workstream C tests. Run: .venv/bin/python -m pytest tool/tests/test_matching.py
Live tests read tool/build/collections.duckdb read-only. Synthetic tests use in-memory frames only
(is_synthetic rows never touch real data or metrics)."""
import datetime as dt
import sys
import tempfile
from pathlib import Path

import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "collections"))
import matching  # noqa: E402

AS_OF = "2026-10-31"
_CACHE = {}


def live():
    if "c" not in _CACHE:
        _CACHE["c"] = matching.match_candidates(AS_OF)
    return _CACHE["c"]


def top(pid):
    c = live()
    return c[(c.payment_id == pid) & c.is_top].iloc[0]


# ------------------------------------------------------------ acceptance on the 7 live receipts

def test_seven_receipts_present():
    assert live().payment_id.nunique() == 7


def test_memo_id_auto():
    for pid, inv in [("PAY-65806", "INV-25845"), ("PAY-65807", "INV-25937")]:
        r = top(pid)
        assert r.invoice_id == inv and r.band == "auto" and r.f_memo_id


def test_jessop_single_invoice():
    r = top("PAY-65750")
    assert r.invoice_id == "INV-25784" and r.band == "auto"
    assert r.match_kind == "name_amount"  # one invoice covers it; no combination needed


def test_brandt_upper_case_not_castell():
    c = live()
    rows = c[c.payment_id == "PAY-65766"]
    assert rows.iloc[0].invoice_id == "INV-25806"
    assert "INV-25764" not in set(rows.invoice_id)  # Castell Engineering, same amount, other customer


def test_achebe_implementation_invoice():
    r = top("PAY-65796")
    assert r.invoice_id == "INV-25951" and r.invoice_type == "implementation"
    assert "INV-25950" not in set(live().query("payment_id == 'PAY-65796'").invoice_id)


def test_yardley_memo_beats_equal_amounts():
    r = top("PAY-65808")
    assert r.invoice_id == "INV-25867" and r.band == "auto"


def test_kingsway_ambiguous_both_held():
    rows = live().query("payment_id == 'PAY-65805'")
    assert set(rows.band) == {"ambiguous"}
    assert set(rows.invoice_id) == {"INV-25852", "INV-25469"}
    assert rows.block_customer_reminders.all()
    assert not rows.invoice_paid_at_bank.any()
    assert rows.evidence.str.contains("service").all()


def test_blocks_cover_every_payer_customer():
    b = matching.customer_blocks(AS_OF, cands=live())
    assert len(b) == 7 and b.block_customer_reminders.all()
    assert "C1505" in set(b.customer_id)  # Achebe: blocks INV-25950 too (Maya)


def test_contract_columns():
    for col in ["as_of", "payment_id", "invoice_id", "score", "band", "reasons"]:
        assert col in live().columns
    assert set(live().band) <= {"auto", "suggest", "ambiguous", "none"}


# ------------------------------------------------------------ parsing

def test_memo_formats():
    assert matching.parse_memo("INV-25845")[0] == ["INV-25845"]
    assert matching.parse_memo("Invoice 25937")[0] == ["INV-25937"]
    ids, hints = matching.parse_memo("inv25867 Yardley")
    assert ids == ["INV-25867"] and hints == ["yardley"]
    assert matching.parse_memo("Jessop payment") == ([], ["jessop"])
    assert matching.parse_memo(None) == ([], [])


def test_name_levels():
    n = matching.norm_name
    assert matching.name_level(n("ACHEBE + PEMBERTON ARCHITECTS"), n("Achebe + Pemberton Architects")) == "exact"
    assert matching.name_level(n("ABARA"), n("Abara Consulting")) == "prefix"
    assert matching.name_level(n("Castell"), n("Castellano, Crane & Co")) is None


# ------------------------------------------------------------ synthetic cases

def _inv(rows):
    base = dict(type="subscription", issue_date=pd.Timestamp("2026-09-01"), due_date=pd.Timestamp("2026-10-01"),
                service_period_months=1, service_end=pd.Timestamp("2026-09-30"), payment_method="ach",
                status_asof="overdue", days_past_due=30, payer_median_days_late=3.0, days_off_usual_timing=27,
                age_rank_same_amount=1)
    return pd.DataFrame([{**base, **r} for r in rows])


CUSTS = pd.DataFrame({"customer_id": ["S1", "S2", "S3"],
                      "customer_name": ["Synth Alpha Partners", "Synth Alpha Media", "Other Co"],
                      "signup_date": [pd.Timestamp("2020-01-01")] * 3})
CUSTS["name_norm"] = CUSTS.customer_name.map(matching.norm_name)
CUSTS["first_word"] = CUSTS.name_norm.str.split().str[0]


def _run(rec, inv):
    r = pd.DataFrame([{"payment_id": "SYN-1", "received_date": dt.date(2026, 10, 31), "method": "ach",
                       "memo": None, "as_of": dt.date(2026, 10, 31), "is_synthetic": True, **rec}])
    return matching.match_receipts(r, inv, CUSTS)


def test_auto_never_picks_between_equal_amounts_without_memo():
    inv = _inv([dict(invoice_id="INV-90001", customer_id="S1", customer_name="Synth Alpha Partners", amount=500.0),
                dict(invoice_id="INV-90002", customer_id="S1", customer_name="Synth Alpha Partners", amount=500.0,
                     age_rank_same_amount=2)])
    c = _run(dict(amount=500.0, payer_name="SYNTH ALPHA PARTNERS"), inv)
    assert set(c.band) == {"ambiguous"} and c.block_customer_reminders.all()


def test_combined_payment_is_suggest_not_auto():
    inv = _inv([dict(invoice_id="INV-90001", customer_id="S1", customer_name="Synth Alpha Partners", amount=300.0),
                dict(invoice_id="INV-90002", customer_id="S1", customer_name="Synth Alpha Partners", amount=200.0)])
    c = _run(dict(amount=500.0, payer_name="Synth Alpha Partners"), inv)
    assert set(c.band) == {"suggest"} and set(c.invoice_id) == {"INV-90001", "INV-90002"}
    assert set(c.match_kind) == {"combination"}


def test_partial_payment_is_suggest():
    inv = _inv([dict(invoice_id="INV-90001", customer_id="S1", customer_name="Synth Alpha Partners", amount=900.0)])
    c = _run(dict(amount=400.0, payer_name="Synth Alpha Partners"), inv)
    assert c.band.iloc[0] == "suggest" and c.match_kind.iloc[0] == "partial"


def test_truncated_name_shared_by_two_customers_not_auto():
    inv = _inv([dict(invoice_id="INV-90001", customer_id="S1", customer_name="Synth Alpha Partners", amount=700.0)])
    c = _run(dict(amount=700.0, payer_name="SYNTH ALPHA"), inv)
    assert c.band.iloc[0] == "suggest"


def test_memo_amount_mismatch_not_auto():
    inv = _inv([dict(invoice_id="INV-90001", customer_id="S1", customer_name="Synth Alpha Partners", amount=700.0)])
    c = _run(dict(amount=650.0, payer_name="Synth Alpha Partners", memo="INV-90001"), inv)
    assert c.band.iloc[0] == "suggest"


def test_w1_memo_invoice_with_unknown_payer_capped_at_suggest():
    inv = _inv([dict(invoice_id="INV-90001", customer_id="S1", customer_name="Synth Alpha Partners", amount=700.0)])
    c = _run(dict(amount=700.0, payer_name="ZZZ HOLDINGS PARENT CORP", memo="INV-90001"), inv)
    assert c.band.iloc[0] == "suggest" and c.invoice_id.iloc[0] == "INV-90001"


def test_w2_memo_invoice_not_open_capped_at_suggest():
    inv = _inv([dict(invoice_id="INV-90001", customer_id="S1", customer_name="Synth Alpha Partners", amount=700.0)])
    c = _run(dict(amount=700.0, payer_name="Synth Alpha Partners", memo="INV-90099"), inv)
    assert c.band.iloc[0] == "suggest" and c.invoice_id.iloc[0] == "INV-90001"
    assert "not open" in c.receipt_notes.iloc[0]


def test_unknown_payer_amount_only_blocks_candidate():
    inv = _inv([dict(invoice_id="INV-90003", customer_id="S3", customer_name="Other Co", amount=123.0)])
    c = _run(dict(amount=123.0, payer_name="ZZZ HOLDINGS"), inv)
    assert c.band.iloc[0] == "suggest" and c.block_customer_reminders.iloc[0]


def test_no_candidate_is_none():
    c = _run(dict(amount=1.0, payer_name="ZZZ HOLDINGS"), _inv([dict(invoice_id="INV-90003", customer_id="S3",
                                                                      customer_name="Other Co", amount=5.0)]))
    assert c.band.iloc[0] == "none" and c.invoice_id.isna().all()


# ------------------------------------------------------------ backtest (October 2026 window, metrics in DuckDB)

def test_backtest_auto_band_zero_wrong():
    bt = matching.backtest_matching("2026-10-01", "2026-10-31")
    assert len(bt) > 0 and bt.true_invoice_id.notna().all()
    with tempfile.TemporaryDirectory() as d:
        p = Path(d) / "bt.parquet"
        bt.to_parquet(p, index=False)
        m = matching.backtest_metrics(p, "2026-10-01", "2026-10-31")
    assert int(m["totals"].auto_wrong.iloc[0]) == 0
    assert set(m) >= {"by_band", "totals", "weekly_load", "misses"}
