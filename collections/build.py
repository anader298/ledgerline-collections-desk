"""Build tool/build/collections.duckdb from the Ledgerline data room.

    python tool/collections/build.py [--data-room PATH] [--as-of 2026-10-31]

Steps: load every CSV of the data room into schema `raw` (and the markdown
docs into raw.docs), create the four as-of macros in schema `core`, take
snapshot tables for the build date, run the reconciliation checks, write
tool/build/recon_report.md. Exits 1 when a critical check fails.

The data room is only read. The database is written to a temp file and
moved into place at the end, so readers never see a half-built file.
"""
from __future__ import annotations

import argparse
import datetime as dt
import hashlib
import os
import sys
import time
from pathlib import Path

import duckdb

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import core_sql  # noqa: E402
import recon  # noqa: E402

TOOL = HERE.parent
# The data room is not in the repo. Point DATA_ROOM at the folder that holds README.md, finance/, support/ ...
# Default: ../ledgerline-data-room, a folder next to the repo (README "Run it").
# v2: the repo bundles the fictional data room in demo-data/; it is the default when present
_BUNDLED = TOOL / "demo-data" / "ledgerline-data-room"
DEFAULT_DATA_ROOM = Path(os.environ.get("DATA_ROOM") or (_BUNDLED if _BUNDLED.is_dir() else TOOL.parent / "ledgerline-data-room"))


def check_data_room(data_room: Path) -> None:
    """Stop with a plain message when the data room is not where we look."""
    if not data_room.is_dir():
        raise SystemExit(
            f"Data room not found: {data_room}\n"
            "Collections Desk reads the Ledgerline data room CSVs and never copies them into the repo.\n"
            "Put it next to the repo as ledgerline-data-room/ (the default), or set DATA_ROOM to the folder that holds\n"
            "README.md, finance/, support/ and customers/, for example:\n"
            "  DATA_ROOM=/path/to/ledgerline-data-room make run")
    missing = [d for d in ("finance", "support", "customers") if not (data_room / d).is_dir()]
    if missing:
        raise SystemExit(f"{data_room} does not look like the Ledgerline data room (missing {', '.join(missing)}/). "
                         "Set DATA_ROOM to the folder that holds README.md, finance/, support/ and customers/.")
DEFAULT_DB = TOOL / "build" / "collections.duckdb"


def sha256(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def load_raw(con, data_room: Path) -> int:
    con.execute("CREATE SCHEMA raw")
    con.execute("""CREATE TABLE raw._manifest (
        table_name VARCHAR, source_path VARCHAR, bytes BIGINT, sha256 VARCHAR,
        csv_data_rows BIGINT, loaded_rows BIGINT, n_columns INTEGER)""")
    csvs = sorted(data_room.rglob("*.csv"))
    if not csvs:
        raise SystemExit(f"No CSV files under {data_room}")
    for p in csvs:
        table = f"{p.parent.name}_{p.stem}"
        con.execute(f'CREATE TABLE raw."{table}" AS '
                    "SELECT * FROM read_csv_auto(?, header=true, sample_size=-1)", [str(p)])
        loaded = con.execute(f'SELECT count(*) FROM raw."{table}"').fetchone()[0]
        text_rows = con.execute("SELECT count(*) FROM read_csv(?, header=true, all_varchar=true)",
                                [str(p)]).fetchone()[0]
        ncols = len(con.execute(f'SELECT * FROM raw."{table}" LIMIT 0').description)
        con.execute("INSERT INTO raw._manifest VALUES (?,?,?,?,?,?,?)",
                    [table, str(p.relative_to(data_room)), p.stat().st_size, sha256(p),
                     text_rows, loaded, ncols])
    # Policy and template text, so rules can quote it from the database.
    con.execute("CREATE TABLE raw.docs (path VARCHAR, text VARCHAR)")
    for p in sorted(data_room.rglob("*.md")):
        con.execute("INSERT INTO raw.docs VALUES (?, ?)",
                    [str(p.relative_to(data_room)), p.read_text(encoding="utf-8")])
    return len(csvs)


def check_required(con) -> None:
    need = {
        "finance_invoices": ["invoice_id", "customer_id", "customer_name", "type", "issue_date",
                             "due_date", "amount", "status", "paid_date", "payment_method"],
        "finance_payments": ["payment_id", "received_date", "amount", "method", "payer_name",
                             "memo", "applied_date", "invoice_id"],
        "finance_ar_aging": ["invoice_id", "amount", "days_past_due", "bucket", "status"],
        "finance_balance_sheet_monthly": ["month", "accounts_receivable", "unapplied_cash_receipts",
                                          "cash_collected_in_month"],
        "customers_customers": ["customer_id", "name", "country", "account_manager", "signup_date"],
        "customers_contacts": ["contact_id", "customer_id", "first_name", "last_name", "email",
                               "role", "status"],
        "customers_contracts": ["customer_id", "term_start", "term_end", "plan", "arr"],
        "support_tickets": ["ticket_id", "created_at", "customer_id", "subject", "body",
                            "category", "priority", "status", "resolved_at"],
    }
    missing = []
    for table, cols in need.items():
        have = {r[0] for r in con.execute(
            "SELECT column_name FROM information_schema.columns "
            "WHERE table_schema='raw' AND table_name=?", [table]).fetchall()}
        if not have:
            missing.append(f"raw.{table} (table)")
        missing += [f"raw.{table}.{c}" for c in cols if c not in have]
    if missing:
        raise SystemExit("Data room is missing: " + ", ".join(missing))


def snapshot(con, as_of: str) -> None:
    """Materialise the four objects for the build date (for fast UI reads).
    The macros stay the source of truth; snapshots carry an as_of column."""
    for name in core_sql.MACROS:
        con.execute(f"CREATE OR REPLACE TABLE core.snapshot_{name} AS "
                    f"SELECT * FROM core.{name}(DATE '{as_of}')")


def build(data_room: Path, db_path: Path, as_of: str) -> tuple[list[dict], float, Path]:
    t0 = time.time()
    db_path.parent.mkdir(parents=True, exist_ok=True)
    tmp = db_path.with_suffix(".duckdb.tmp")
    for f in (tmp, Path(str(tmp) + ".wal")):
        if f.exists():
            f.unlink()
    con = duckdb.connect(str(tmp))
    n_csv = load_raw(con, data_room)
    check_required(con)
    core_sql.create_core(con)
    snapshot(con, as_of)
    results = recon.run_checks(con, as_of)
    recon.write_results(con, results)
    elapsed = time.time() - t0
    con.execute("""CREATE TABLE core.build_meta AS SELECT
        CAST(? AS DATE) AS as_of, CAST(? AS TIMESTAMP) AS built_at, ? AS data_room,
        ? AS n_csv, ? AS build_seconds, ? AS recon_failed, ? AS duckdb_version""",
                [as_of, dt.datetime.now().replace(microsecond=0), str(data_room), n_csv,
                 round(elapsed, 2), sum(r["result"] == "FAIL" for r in results),
                 duckdb.__version__])
    con.close()
    return results, elapsed, tmp


def main() -> int:
    ap = argparse.ArgumentParser(description="Build the collections data layer.")
    ap.add_argument("--data-room", default=str(DEFAULT_DATA_ROOM))
    ap.add_argument("--as-of", default=core_sql.AS_OF_DEFAULT)
    ap.add_argument("--db", default=str(DEFAULT_DB))
    ap.add_argument("--report", default=str(recon.REPORT))
    ap.add_argument("--allow-fail", action="store_true",
                    help="publish the database even if a critical check fails (exit code stays 1)")
    args = ap.parse_args()
    as_of = dt.date.fromisoformat(args.as_of).isoformat()
    data_room = Path(args.data_room).expanduser().resolve()
    check_data_room(data_room)
    db_path = Path(args.db).resolve()
    if db_path.is_relative_to(data_room):
        raise SystemExit("Refusing to write inside the data room.")

    results, elapsed, tmp = build(data_room, db_path, as_of)
    failed = [r for r in results if r["result"] == "FAIL"]
    if failed and not args.allow_fail:
        kept = db_path.with_name(db_path.stem + ".failed.duckdb")
        os.replace(tmp, kept)
    else:
        os.replace(tmp, db_path)
    report = recon.report_markdown(results, as_of, elapsed)
    Path(args.report).write_text(report, encoding="utf-8")

    for r in results:
        if r["severity"] in ("critical", "warn"):
            print(f"  {r['result']:<4} {r['check_id']} {r['name']}"
                  + (f"  actual={r['actual']} expected={r['expected']}" if r["result"] == "FAIL" else "")
                  + (f"  {r['error']}" if r["error"] and r["result"] != "skip" else "")
                  + (f"  {r['detail']}" if r.get("detail") else ""))
    for r in results:
        if r["severity"] == "info":
            print(f"  info {r['check_id']} {r['description']}: {recon._fmt(r['actual'])}")
    print(f"Built {db_path} as of {as_of} in {elapsed:.1f}s. Report: {args.report}")
    if failed:
        print(f"\nBOOKS DO NOT TIE: {len(failed)} critical check(s) failed: "
              + ", ".join(r["check_id"] + " " + r["name"] for r in failed), file=sys.stderr)
        if not args.allow_fail:
            print(f"The previous {db_path.name} was left in place; the failed build is "
                  f"{db_path.stem}.failed.duckdb. Rerun with --allow-fail to publish it anyway.",
                  file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
