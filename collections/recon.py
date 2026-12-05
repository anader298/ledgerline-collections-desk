"""Reconciliation rules for the collections data layer.

Each check is a named SQL query that returns one number (`actual`), compared
with an expected number (a literal or a second query). `critical` checks
stop the build when they fail; `info` checks are figures shown in the UI
footer and always pass.

Run standalone (read-only) against a built database:
    python tool/collections/recon.py [--db PATH] [--as-of DATE]
"""
from __future__ import annotations

import argparse
import datetime as dt
from dataclasses import dataclass
from pathlib import Path

TOOL = Path(__file__).resolve().parents[1]
DEFAULT_DB = TOOL / "build" / "collections.duckdb"
REPORT = TOOL / "build" / "recon_report.md"

# The aging file carries no date. Its as-of date is the one at which its
# days_past_due agree with due_date (2026-10-31; check R06 proves it).
AGING_AS_OF = "(SELECT max(due_date + CAST(days_past_due AS INTEGER)) FROM raw.finance_ar_aging WHERE days_past_due > 0)"

# Month-end AR and unapplied cash rebuilt from the ledger for every month in
# the balance sheet, up to the as-of date.
MONTH_ENDS = """
WITH me AS (
    SELECT month,
           CAST(strptime(month, '%Y-%m') + INTERVAL 1 MONTH - INTERVAL 1 DAY AS DATE) AS d,
           accounts_receivable, unapplied_cash_receipts, cash_collected_in_month
    FROM raw.finance_balance_sheet_monthly
)
SELECT me.*,
  (SELECT coalesce(sum(amount), 0) FROM raw.finance_invoices i
    WHERE i.issue_date <= me.d AND (i.paid_date IS NULL OR i.paid_date > me.d)) AS ar_ledger,
  (SELECT coalesce(sum(amount), 0) FROM raw.finance_payments y
    WHERE y.received_date <= me.d AND (y.applied_date IS NULL OR y.applied_date > me.d)) AS unapplied_ledger,
  (SELECT coalesce(sum(amount), 0) FROM raw.finance_payments y
    WHERE y.received_date BETWEEN date_trunc('month', me.d) AND me.d) AS received_in_month
FROM me WHERE me.d <= CAST('{as_of}' AS DATE)
"""


@dataclass
class Check:
    check_id: str
    name: str
    description: str
    sql: str                       # returns one number
    expected: float | str = 0      # number, or SQL returning one number
    severity: str = "critical"     # critical | warn | info
    detail_sql: str | None = None  # returns one text value shown next to the result
    tolerance: float = 0.5         # dollars or count
    applies: str = "always"        # always | aging_date | month_end


CHECKS: list[Check] = [
    Check("R01", "load_row_counts",
          "Every CSV loaded with the same row count as a plain text parse of the file.",
          "SELECT count(*) FROM raw._manifest WHERE csv_data_rows <> loaded_rows"),
    Check("R02", "ar_equals_balance_sheet_asof",
          "Unpaid invoices at the as-of date equal balance sheet accounts receivable for that month end.",
          "SELECT sum(amount) FROM core.invoice_state('{as_of}') WHERE is_unpaid_ledger",
          "SELECT accounts_receivable FROM raw.finance_balance_sheet_monthly WHERE month = strftime(CAST('{as_of}' AS DATE), '%Y-%m')",
          applies="month_end"),
    Check("R03", "ar_ties_every_month_end",
          "Months where ledger AR (unpaid by ledger date, written-off counted until write-off) differs from the balance sheet. Covers every month end up to the as-of date.",
          "SELECT count(*) FROM (" + MONTH_ENDS + ") WHERE abs(ar_ledger - accounts_receivable) > 0.5"),
    Check("R04", "unapplied_equals_balance_sheet_asof",
          "Unapplied receipts at the as-of date equal balance sheet unapplied_cash_receipts.",
          "SELECT coalesce(sum(amount), 0) FROM core.unapplied_receipts('{as_of}')",
          "SELECT unapplied_cash_receipts FROM raw.finance_balance_sheet_monthly WHERE month = strftime(CAST('{as_of}' AS DATE), '%Y-%m')",
          applies="month_end"),
    Check("R05", "unapplied_ties_every_month_end",
          "Months where receipts received but not yet applied differ from balance sheet unapplied_cash_receipts.",
          "SELECT count(*) FROM (" + MONTH_ENDS + ") WHERE abs(unapplied_ledger - unapplied_cash_receipts) > 0.5"),
    Check("R06", "aging_file_date",
          "The AR aging file's days_past_due all agree with one as-of date (rows that disagree).",
          "SELECT count(*) FROM raw.finance_ar_aging WHERE days_past_due > 0 AND due_date + CAST(days_past_due AS INTEGER) <> " + AGING_AS_OF),
    Check("R07", "aging_same_invoices",
          "Invoices in AR aging but not unpaid in the ledger, plus the reverse, at the aging date.",
          """SELECT count(*) FROM (
               (SELECT invoice_id FROM raw.finance_ar_aging
                EXCEPT SELECT invoice_id FROM core.invoice_state('{as_of}') WHERE is_unpaid_ledger)
               UNION ALL
               (SELECT invoice_id FROM core.invoice_state('{as_of}') WHERE is_unpaid_ledger
                EXCEPT SELECT invoice_id FROM raw.finance_ar_aging))""",
          applies="aging_date"),
    Check("R08", "aging_amount",
          "AR aging total equals unpaid ledger total at the aging date.",
          "SELECT sum(amount) FROM core.invoice_state('{as_of}') WHERE is_unpaid_ledger",
          "SELECT sum(amount) FROM raw.finance_ar_aging", applies="aging_date"),
    Check("R09", "aging_status_bucket_dpd",
          "Aging rows whose status, bucket or days past due differ from the as-of view.",
          """SELECT count(*) FROM raw.finance_ar_aging a JOIN core.invoice_state('{as_of}') s USING (invoice_id)
             WHERE a.status <> s.status_asof OR a.bucket <> s.aging_bucket
                OR a.days_past_due <> greatest(0, s.days_past_due) OR a.amount <> s.amount""",
          applies="aging_date"),
    Check("R10", "cash_collected_every_month",
          "Months where receipts by bank date differ from balance sheet cash_collected_in_month.",
          "SELECT count(*) FROM (" + MONTH_ENDS + ") WHERE abs(received_in_month - cash_collected_in_month) > 0.5"),
    Check("R11", "paid_invoice_one_payment",
          "Paid invoices without exactly one payment of the same amount applied on the paid date.",
          """SELECT count(*) FROM raw.finance_invoices i WHERE i.status = 'paid' AND
             (SELECT count(*) FROM raw.finance_payments y WHERE y.invoice_id = i.invoice_id
                AND y.amount = i.amount AND y.applied_date = i.paid_date) <> 1"""),
    Check("R12", "payment_not_applied_before_received",
          "Payments applied before they were received.",
          "SELECT count(*) FROM raw.finance_payments WHERE applied_date < received_date"),
    Check("R13", "unpaid_have_contact_email",
          "Unpaid invoices at the as-of date with no contact email.",
          "SELECT count(*) FROM core.invoice_state('{as_of}') WHERE is_unpaid_ledger AND contact_email IS NULL"),
    Check("R14", "no_rows_after_as_of",
          "Rows in the as-of views dated after the as-of date (invoices, receipts, tickets, payments).",
          """SELECT (SELECT count(*) FROM core.invoice_state('{as_of}') WHERE issue_date > CAST('{as_of}' AS DATE) OR closed_date_asof > CAST('{as_of}' AS DATE))
                  + (SELECT count(*) FROM core.unapplied_receipts('{as_of}') WHERE received_date > CAST('{as_of}' AS DATE))
                  + (SELECT count(*) FROM core.tickets('{as_of}') WHERE CAST(created_at AS DATE) > CAST('{as_of}' AS DATE) OR CAST(resolved_at_asof AS DATE) > CAST('{as_of}' AS DATE))
                  + (SELECT count(*) FROM core.customer_pay_history('{as_of}') WHERE last_payment_date > CAST('{as_of}' AS DATE))"""),
    Check("R15", "invoice_customer_exists",
          "Invoices whose customer_id is not in customers.",
          "SELECT count(*) FROM raw.finance_invoices i WHERE NOT EXISTS (SELECT 1 FROM raw.customers_customers c WHERE c.customer_id = i.customer_id)"),
    Check("R16", "one_contract_in_force",
          "Customers with more than one contract term in force at the as-of date (would double count ARR).",
          """SELECT count(*) FROM (SELECT customer_id FROM raw.customers_contracts
             WHERE CAST('{as_of}' AS DATE) BETWEEN term_start AND term_end GROUP BY 1 HAVING count(*) > 1)"""),
    Check("R17", "invoice_state_one_row_per_invoice",
          "Duplicate invoice ids in invoice_state (a join fanned out).",
          "SELECT count(*) - count(DISTINCT invoice_id) FROM core.invoice_state('{as_of}')"),
    Check("R18", "unapplied_payments_have_no_invoice",
          "Unapplied receipts at the data date that carry an invoice id (the ledger says they are applied).",
          "SELECT count(*) FROM raw.finance_payments WHERE applied_date IS NULL AND invoice_id IS NOT NULL"),
    Check("R19", "top50_boundary_tie",
          "Customers sharing the ARR of rank 50 (tie at the top 50 boundary). Broken by customer_id ascending; WARN, not a failure.",
          """WITH r AS (SELECT customer_id, arr, row_number() OVER (ORDER BY arr DESC, customer_id) rn
                       FROM raw.customers_contracts WHERE CAST('{as_of}' AS DATE) BETWEEN term_start AND term_end)
             SELECT CASE WHEN count(*) > 1 THEN count(*) ELSE 0 END FROM r
             WHERE arr = (SELECT arr FROM r WHERE rn = 50)""",
          severity="warn",
          detail_sql="""WITH r AS (SELECT customer_id, arr, row_number() OVER (ORDER BY arr DESC, customer_id) rn,
                                        rank() OVER (ORDER BY arr DESC) rk
                                 FROM raw.customers_contracts WHERE CAST('{as_of}' AS DATE) BETWEEN term_start AND term_end),
             t AS (SELECT r.*, c.name FROM r JOIN raw.customers_customers c USING (customer_id)
                   WHERE arr = (SELECT arr FROM r WHERE rn = 50))
             SELECT CASE WHEN count(*) > 1 THEN
               'ARR ' || any_value(arr) || ' shared by ' ||
               string_agg(name || ' (' || customer_id || ', position ' || rn || ')', ' and ' ORDER BY rn) ||
               '; rank() puts all of them at ' || min(rk) || ', so ' ||
               CASE WHEN max(rn) <= 50 THEN 'all are inside the top 50 under either order'
                    ELSE 'the tie-break decides who is in the top 50' END END
             FROM t"""),
    # Figures for the UI footer.
    Check("I01", "unpaid_count", "Unpaid invoices (ledger).",
          "SELECT count(*) FROM core.invoice_state('{as_of}') WHERE is_unpaid_ledger", severity="info"),
    Check("I02", "unpaid_amount", "Unpaid invoices, USD.",
          "SELECT coalesce(sum(amount), 0) FROM core.invoice_state('{as_of}') WHERE is_unpaid_ledger", severity="info"),
    Check("I03", "overdue_count", "Overdue or failed card invoices.",
          "SELECT count(*) FROM core.invoice_state('{as_of}') WHERE status_asof IN ('overdue', 'payment_failed')", severity="info"),
    Check("I04", "overdue_amount", "Overdue or failed card invoices, USD.",
          "SELECT coalesce(sum(amount), 0) FROM core.invoice_state('{as_of}') WHERE status_asof IN ('overdue', 'payment_failed')", severity="info"),
    Check("I05", "unapplied_count", "Unapplied receipts.",
          "SELECT count(*) FROM core.unapplied_receipts('{as_of}')", severity="info"),
    Check("I06", "unapplied_amount", "Unapplied receipts, USD.",
          "SELECT coalesce(sum(amount), 0) FROM core.unapplied_receipts('{as_of}')", severity="info"),
    Check("I07", "unpaid_named_in_tickets", "Unpaid invoices named by id in a ticket.",
          """SELECT count(DISTINCT s.invoice_id) FROM core.invoice_state('{as_of}') s
             JOIN (SELECT unnest(invoice_ids_mentioned) AS invoice_id FROM core.tickets('{as_of}')) t USING (invoice_id)
             WHERE s.is_unpaid_ledger""", severity="info"),
    Check("I08", "top50_overdue_count", "Overdue invoices at top 50 accounts (ARR in force).",
          "SELECT count(*) FROM core.invoice_state('{as_of}') WHERE is_top50 AND status_asof IN ('overdue', 'payment_failed')", severity="info"),
    Check("I09", "top50_overdue_amount", "Overdue invoices at top 50 accounts, USD.",
          "SELECT coalesce(sum(amount), 0) FROM core.invoice_state('{as_of}') WHERE is_top50 AND status_asof IN ('overdue', 'payment_failed')", severity="info"),
    Check("I10", "stale_contact_unpaid", "Unpaid invoices whose customer still has a departed billing contact on invoice emails.",
          "SELECT count(*) FROM core.invoice_state('{as_of}') WHERE is_unpaid_ledger AND contact_is_stale", severity="info"),
]


def _scalar(con, sql: str, as_of: str):
    row = con.execute(sql.replace("{as_of}", as_of)).fetchone()
    return None if row is None else row[0]


def _applies(con, check: Check, as_of: str) -> bool:
    if check.applies == "always":
        return True
    d = dt.date.fromisoformat(as_of)
    if check.applies == "month_end":
        month_end = (d + dt.timedelta(days=1)).day == 1
        has_row = _scalar(con, "SELECT count(*) FROM raw.finance_balance_sheet_monthly "
                               "WHERE month = strftime(CAST('{as_of}' AS DATE), '%Y-%m')", as_of)
        return month_end and has_row > 0
    if check.applies == "aging_date":
        return str(_scalar(con, "SELECT " + AGING_AS_OF, as_of)) == as_of
    raise ValueError(check.applies)


def run_checks(con, as_of: str) -> list[dict]:
    """Run every check. Returns one dict per check."""
    results = []
    for c in CHECKS:
        r = {"check_id": c.check_id, "name": c.name, "description": c.description,
             "severity": c.severity, "as_of": as_of, "actual": None, "expected": None,
             "result": "skip", "error": None, "detail": None}
        try:
            if not _applies(con, c, as_of):
                r["result"] = "skip"
                r["error"] = f"not applicable at {as_of} ({c.applies})"
                results.append(r)
                continue
            actual = _scalar(con, c.sql, as_of)
            r["actual"] = None if actual is None else float(actual)
            if c.detail_sql:
                r["detail"] = _scalar(con, c.detail_sql, as_of)
            if c.severity == "info":
                r["result"] = "info"
            elif c.severity == "warn":
                r["result"] = "WARN" if actual else "pass"
            else:
                exp = c.expected
                if isinstance(exp, str):
                    exp = _scalar(con, exp, as_of)
                r["expected"] = None if exp is None else float(exp)
                ok = (actual is not None and exp is not None
                      and abs(float(actual) - float(exp)) <= c.tolerance)
                r["result"] = "pass" if ok else "FAIL"
        except Exception as e:  # a broken check is a failed check
            r["result"] = "FAIL" if c.severity == "critical" else "error"
            r["error"] = f"{type(e).__name__}: {str(e).splitlines()[0][:300]}"
        results.append(r)
    return results


def write_results(con, results: list[dict]) -> None:
    con.execute("""CREATE OR REPLACE TABLE core.recon_results (
        check_id VARCHAR, name VARCHAR, description VARCHAR, severity VARCHAR,
        as_of DATE, actual DOUBLE, expected DOUBLE, result VARCHAR, error VARCHAR,
        checked_at TIMESTAMP, detail VARCHAR)""")
    now = dt.datetime.now().replace(microsecond=0)
    for r in results:
        con.execute("INSERT INTO core.recon_results VALUES (?,?,?,?,?,?,?,?,?,?,?)",
                    [r["check_id"], r["name"], r["description"], r["severity"], r["as_of"],
                     r["actual"], r["expected"], r["result"], r["error"], now, r["detail"]])


def _fmt(v) -> str:
    if v is None:
        return ""
    return f"{v:,.0f}" if float(v).is_integer() else f"{v:,.2f}"


def report_markdown(results: list[dict], as_of: str, build_seconds: float | None = None) -> str:
    n_fail = sum(r["result"] == "FAIL" for r in results)
    n_pass = sum(r["result"] == "pass" for r in results)
    lines = [f"# Reconciliation report, as of {as_of}", ""]
    lines.append(f"Result: **{'FAIL' if n_fail else 'PASS'}**. {n_pass} checks pass, "
                 f"{n_fail} fail, {sum(r['result'] == 'WARN' for r in results)} warn, {sum(r['result'] == 'skip' for r in results)} not applicable.")
    if build_seconds is not None:
        lines.append(f"Build time: {build_seconds:.1f} seconds.")
    lines += ["", "Generated by `tool/collections/recon.py`. A failed critical check stops the build.", "",
              "| Id | Check | Result | Actual | Expected | What it tests |", "|---|---|---|---|---|---|"]
    for r in results:
        if r["severity"] == "info":
            continue
        desc = r["description"] + (f" ({r['error']})" if r["error"] else "") + (f" {r['detail']}." if r["detail"] else "")
        lines.append(f"| {r['check_id']} | {r['name']} | {r['result']} | {_fmt(r['actual'])} | "
                     f"{_fmt(r['expected'])} | {desc} |")
    lines += ["", "## Figures at the as-of date", "", "| Id | Figure | Value |", "|---|---|---|"]
    for r in results:
        if r["severity"] == "info":
            lines.append(f"| {r['check_id']} | {r['description']} | {_fmt(r['actual'])} |")
    return "\n".join(lines) + "\n"


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--db", default=str(DEFAULT_DB))
    ap.add_argument("--as-of", default="2026-10-31")
    args = ap.parse_args()
    import duckdb
    con = duckdb.connect(args.db, read_only=True)
    results = run_checks(con, args.as_of)
    print(report_markdown(results, args.as_of))
    return 1 if any(r["result"] == "FAIL" for r in results) else 0


if __name__ == "__main__":
    raise SystemExit(main())
