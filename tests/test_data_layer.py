"""Acceptance tests for workstream A (data layer and reconciliation).

Run either way:
    python tool/tests/test_data_layer.py
    python -m pytest tool/tests/test_data_layer.py

Needs a built tool/build/collections.duckdb (python tool/collections/build.py).
The build-time test rebuilds into a temp folder and never touches that file.
"""
from __future__ import annotations

import sys
import tempfile
import time
from pathlib import Path

import duckdb

TOOL = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(TOOL / "collections"))
import build  # noqa: E402
import core_sql  # noqa: E402
import core_views  # noqa: E402

AS_OF = "2026-10-31"
CONTRACT = {
    "invoice_state": ["invoice_id", "customer_id", "customer_name", "type", "issue_date", "due_date",
                      "amount", "payment_method", "is_unpaid_ledger", "days_past_due", "plan",
                      "arr_asof", "arr_rank", "is_top50", "account_manager", "country",
                      "contact_name", "contact_email", "contact_is_stale", "renewal_date",
                      "is_synthetic"],
    "unapplied_receipts": ["payment_id", "received_date", "amount", "method", "payer_name", "memo"],
    "tickets": ["ticket_id", "customer_id", "created_at", "status_asof", "category", "priority",
                "subject", "body", "invoice_ids_mentioned"],
    "customer_pay_history": ["customer_id", "n_paid", "median_days_late", "pct_late",
                             "last_payment_date"],
}

_con = None


def con():
    global _con
    if _con is None:
        _con = core_views.connect()
    return _con


def one(sql, *params):
    return con().execute(sql, list(params)).fetchone()


# ---------------------------------------------------------------- contract

def test_contract_columns():
    for name, cols in CONTRACT.items():
        have = [d[0] for d in con().execute(f"SELECT * FROM core.{name}(DATE '{AS_OF}') LIMIT 0").description]
        missing = [c for c in cols if c not in have]
        assert not missing, f"core.{name} missing {missing}"


def test_receipts_hide_invoice_id():
    have = [d[0] for d in con().execute(f"SELECT * FROM core.unapplied_receipts(DATE '{AS_OF}') LIMIT 0").description]
    assert "invoice_id" not in have and "applied_date" not in have


def test_string_and_python_access():
    a = one("SELECT count(*) FROM core.invoice_state('2026-10-31')")[0]
    b = len(core_views.invoice_state(AS_OF, con=con()))
    assert a == b > 0


# ---------------------------------------------------------- acceptance numbers

def test_unpaid_117_ties_to_aging_and_balance_sheet():
    n, amt = one(f"SELECT count(*), sum(amount) FROM core.invoice_state(DATE '{AS_OF}') WHERE is_unpaid_ledger")
    aging_n, aging_amt = one("SELECT count(*), sum(amount) FROM raw.finance_ar_aging")
    bs = one("SELECT accounts_receivable FROM raw.finance_balance_sheet_monthly WHERE month = '2026-10'")[0]
    assert (n, round(amt)) == (117, 1430632)
    assert (aging_n, round(aging_amt)) == (n, round(amt))
    assert round(amt) == bs


def test_overdue_54():
    n, amt = one(f"""SELECT count(*), sum(amount) FROM core.invoice_state(DATE '{AS_OF}')
                     WHERE status_asof IN ('overdue', 'payment_failed')""")
    assert (n, round(amt)) == (54, 633245)
    # same set via the is_overdue flag
    assert one(f"SELECT count(*) FROM core.invoice_state(DATE '{AS_OF}') WHERE is_overdue")[0] == 54


def test_unapplied_7_ties_to_balance_sheet():
    n, amt = one(f"SELECT count(*), sum(amount) FROM core.unapplied_receipts(DATE '{AS_OF}')")
    bs = one("SELECT unapplied_cash_receipts FROM raw.finance_balance_sheet_monthly WHERE month = '2026-10'")[0]
    assert (n, round(amt)) == (7, 87335) and round(amt) == bs


def test_14_unpaid_named_in_tickets():
    rows = con().execute(f"""
        SELECT DISTINCT s.invoice_id, s.status_asof FROM core.invoice_state(DATE '{AS_OF}') s
        JOIN (SELECT unnest(invoice_ids_mentioned) AS invoice_id FROM core.tickets(DATE '{AS_OF}')) t
          USING (invoice_id) WHERE s.is_unpaid_ledger""").fetchall()
    assert len(rows) == 14
    ids = {r[0] for r in rows}
    assert {"INV-25787", "INV-25712", "INV-25730", "INV-25718"} <= ids


def test_top50_overdue_6():
    n, amt = one(f"""SELECT count(*), sum(amount) FROM core.invoice_state(DATE '{AS_OF}')
                     WHERE is_top50 AND status_asof IN ('overdue', 'payment_failed')""")
    assert (n, round(amt)) == (6, 305760)
    # Measure: ARR of the contract in force equals current_arr at the data date.
    assert one(f"""SELECT count(*) FROM core.invoice_state(DATE '{AS_OF}') s
                   JOIN raw.customers_customers c USING (customer_id)
                   WHERE s.arr_asof IS NOT NULL AND s.arr_asof <> c.current_arr""")[0] == 0
    assert one(f"SELECT count(DISTINCT customer_id) FROM core.invoice_state(DATE '{AS_OF}') WHERE arr_rank <= 50")[0] <= 50


def test_top50_tie_is_warned_and_order_independent():
    # The 49th and 50th customers share ARR 43,680; the count must not depend on the tie-break.
    res, detail = one("SELECT result, detail FROM core.recon_results WHERE check_id = 'R19'")
    assert res == "WARN" and "C1111" in detail and "C1282" in detail
    counts = con().execute(f"""
        WITH od AS (SELECT * FROM core.invoice_state(DATE '{AS_OF}') WHERE is_overdue),
        k AS (SELECT customer_id,
                     row_number() OVER (ORDER BY arr DESC, customer_id) a,
                     row_number() OVER (ORDER BY arr DESC, customer_id DESC) b
              FROM raw.customers_contracts WHERE DATE '{AS_OF}' BETWEEN term_start AND term_end)
        SELECT count(*) FILTER (WHERE a <= 50), sum(amount) FILTER (WHERE a <= 50),
               count(*) FILTER (WHERE b <= 50), sum(amount) FILTER (WHERE b <= 50)
        FROM od JOIN k USING (customer_id)""").fetchone()
    assert counts == (6, 305760.0, 6, 305760.0), counts


def test_every_unpaid_has_active_billing_contact():
    rows = con().execute(f"""
        SELECT s.invoice_id, s.contact_email, k.status, k.role, s.contact_is_fallback
        FROM core.invoice_state(DATE '{AS_OF}') s
        LEFT JOIN raw.customers_contacts k ON k.contact_id = s.contact_id
        WHERE s.is_unpaid_ledger""").fetchall()
    assert len(rows) == 117
    for inv, email, status, role, fb in rows:
        assert email and "@" in email, inv
        assert status == "active", inv
        assert role in core_sql.BILLING_ROLES, (inv, role)
        assert not fb, inv


def test_contact_is_stale_flag():
    # stale flag means: the customer also has a billing contact who left but still gets invoice emails
    bad = one(f"""SELECT count(*) FROM core.invoice_state(DATE '{AS_OF}') s
                  WHERE s.contact_is_stale <> EXISTS (SELECT 1 FROM raw.customers_contacts k
                        WHERE k.customer_id = s.customer_id AND k.status = '{core_sql.STALE_STATUS}')""")[0]
    assert bad == 0
    assert one(f"SELECT count(*) FROM core.invoice_state(DATE '{AS_OF}') WHERE contact_is_stale AND contact_email IN (SELECT email FROM raw.customers_contacts WHERE status <> 'active')")[0] == 0


def test_recon_all_pass():
    rows = con().execute("SELECT check_id, result FROM core.recon_results WHERE severity = 'critical'").fetchall()
    assert rows and all(r == "pass" for _, r in rows), rows


# --------------------------------------------------------------- as-of logic

def test_ticket_status_asof():
    # tickets resolved after the as-of date are open at the as-of date
    n_late = one("SELECT count(*) FROM raw.support_tickets WHERE resolved_at >= TIMESTAMP '2026-11-01'")[0]
    n_open = one(f"SELECT count(*) FROM core.tickets(DATE '{AS_OF}') WHERE status_asof = 'open'")[0]
    raw_open = one("SELECT count(*) FROM raw.support_tickets WHERE status <> 'solved'")[0]
    assert n_open == raw_open + n_late
    # a ticket created on the as-of day is included
    assert one(f"SELECT count(*) FROM core.tickets(DATE '{AS_OF}')")[0] == 1041


def test_paid_later_is_unpaid_earlier():
    # pick an invoice paid in October 2026: unpaid at 2026-09-30 if issued by then
    inv, issue, paid = one("""SELECT invoice_id, issue_date, paid_date FROM raw.finance_invoices
                              WHERE status = 'paid' AND issue_date <= DATE '2026-09-15'
                                AND paid_date >= DATE '2026-10-05' ORDER BY invoice_id LIMIT 1""")
    unpaid, closed = one("SELECT is_unpaid_ledger, closed_date_asof FROM core.invoice_state(DATE '2026-09-30') WHERE invoice_id = ?", inv)
    assert unpaid and closed is None


def test_written_off_until_150_days():
    inv, issue = one("SELECT invoice_id, issue_date FROM raw.finance_invoices WHERE status = 'written_off' ORDER BY issue_date DESC LIMIT 1")
    d_before = issue + __import__("datetime").timedelta(days=149)
    d_after = issue + __import__("datetime").timedelta(days=150)
    st1 = one("SELECT status_asof, is_unpaid_ledger FROM core.invoice_state(?) WHERE invoice_id = ?", d_before, inv)
    st2 = one("SELECT status_asof, is_unpaid_ledger FROM core.invoice_state(?) WHERE invoice_id = ?", d_after, inv)
    assert st1 == ("payment_failed", True) and st2 == ("written_off", False)


def _truncated_copy(cutoff: str):
    """In-memory copy of `raw` holding only what was known at `cutoff`."""
    m = duckdb.connect()
    m.execute(f"ATTACH '{core_views.DB}' AS src (READ_ONLY)")
    m.execute("CREATE SCHEMA raw")
    d = f"DATE '{cutoff}'"
    m.execute(f"""CREATE TABLE raw.finance_invoices AS SELECT * REPLACE (
        CASE WHEN paid_date <= {d} THEN paid_date END AS paid_date,
        CASE WHEN paid_date <= {d} THEN status ELSE 'unknown' END AS status)
        FROM src.raw.finance_invoices WHERE issue_date <= {d}""")
    m.execute(f"""CREATE TABLE raw.finance_payments AS SELECT * REPLACE (
        CASE WHEN applied_date <= {d} THEN applied_date END AS applied_date,
        CASE WHEN applied_date <= {d} THEN invoice_id END AS invoice_id)
        FROM src.raw.finance_payments WHERE received_date <= {d}""")
    m.execute(f"CREATE TABLE raw.customers_contracts AS SELECT * FROM src.raw.customers_contracts WHERE term_start <= {d}")
    m.execute(f"""CREATE TABLE raw.support_tickets AS SELECT * REPLACE (
        CASE WHEN resolved_at < {d} + INTERVAL 1 DAY THEN resolved_at END AS resolved_at,
        CASE WHEN first_response_at < {d} + INTERVAL 1 DAY THEN first_response_at END AS first_response_at,
        CASE WHEN resolved_at < {d} + INTERVAL 1 DAY THEN status ELSE 'unknown' END AS status)
        FROM src.raw.support_tickets WHERE created_at < {d} + INTERVAL 1 DAY""")
    # No dates in these two; they are the 2026-10-31 snapshot in both copies.
    m.execute("CREATE TABLE raw.customers_customers AS SELECT * FROM src.raw.customers_customers")
    m.execute("CREATE TABLE raw.customers_contacts AS SELECT * FROM src.raw.customers_contacts")
    core_sql.create_core(m)
    return m


def _frame(c, name, as_of, key):
    df = c.execute(f"SELECT * FROM core.{name}(DATE '{as_of}') ORDER BY {key}").df()
    return df.astype(object).where(df.notna(), "<null>").astype(str).reset_index(drop=True)


def test_asof_2026_06_30_uses_no_later_data():
    cutoff = "2026-06-30"
    m = _truncated_copy(cutoff)
    for name, key in [("invoice_state", "invoice_id"), ("unapplied_receipts", "payment_id"),
                      ("tickets", "ticket_id"), ("customer_pay_history", "customer_id")]:
        full = _frame(con(), name, cutoff, key)
        cut = _frame(m, name, cutoff, key)
        assert list(full.columns) == list(cut.columns), name
        assert len(full) == len(cut), (name, len(full), len(cut))
        diff = (full != cut).any(axis=1)
        assert not diff.any(), f"{name}: {int(diff.sum())} rows differ, e.g. {full[diff].iloc[0].to_dict()}"
    # and the view is not empty or trivial at that date
    n, amt = one(f"SELECT count(*), sum(amount) FROM core.invoice_state(DATE '{cutoff}') WHERE is_unpaid_ledger")
    bs = one("SELECT accounts_receivable FROM raw.finance_balance_sheet_monthly WHERE month = '2026-06'")[0]
    assert n > 0 and round(amt) == bs
    assert one(f"SELECT count(*) FROM core.tickets(DATE '{cutoff}')")[0] == 0  # ticket history starts 2026-07-01


def test_asof_mid_month_runs():
    for d in ["2026-09-15", "2026-03-16", "2023-01-01"]:
        n = one(f"SELECT count(*) FROM core.invoice_state(DATE '{d}') WHERE is_unpaid_ledger")[0]
        assert n > 0, d


def test_recon_fails_loudly_on_a_break():
    """Change one unpaid invoice amount by $100 in a copy: the AR ties must fail."""
    import recon
    m = duckdb.connect()
    m.execute(f"ATTACH '{core_views.DB}' AS src (READ_ONLY)")
    m.execute("CREATE SCHEMA raw")
    for (t,) in m.execute("SELECT table_name FROM information_schema.tables "
                          "WHERE table_catalog = 'src' AND table_schema = 'raw'").fetchall():
        m.execute(f'CREATE TABLE raw."{t}" AS SELECT * FROM src.raw."{t}"')
    m.execute("UPDATE raw.finance_invoices SET amount = amount + 100 WHERE invoice_id = 'INV-25784'")
    core_sql.create_core(m)
    res = {r["check_id"]: r["result"] for r in recon.run_checks(m, AS_OF)}
    assert res["R02"] == res["R03"] == res["R08"] == res["R09"] == "FAIL", res
    assert res["R05"] == "pass"


# ------------------------------------------------------------------ build

def test_build_under_one_minute():
    with tempfile.TemporaryDirectory() as tmp:
        db = Path(tmp) / "c.duckdb"
        t0 = time.time()
        results, elapsed, built = build.build(build.DEFAULT_DATA_ROOM, db, AS_OF)
        assert time.time() - t0 < 60
        assert not [r for r in results if r["result"] == "FAIL"]


def _main() -> int:
    tests = [(k, v) for k, v in globals().items() if k.startswith("test_") and callable(v)]
    failed = 0
    for name, fn in tests:
        t0 = time.time()
        try:
            fn()
            print(f"PASS {name} ({time.time() - t0:.1f}s)")
        except Exception as e:  # report every failure, then exit 1
            failed += 1
            print(f"FAIL {name}: {type(e).__name__}: {e}")
    print(f"\n{len(tests) - failed} passed, {failed} failed")
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(_main())
