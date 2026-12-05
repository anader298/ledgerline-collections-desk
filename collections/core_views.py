"""Python access to the four contract objects (read-only).

    import sys; sys.path.insert(0, "tool/collections")
    import core_views
    df = core_views.invoice_state("2026-10-31")

Each function returns a pandas DataFrame from the DuckDB macro of the same
name in tool/build/collections.duckdb. Pass `con` to reuse a connection.
Do not import this folder as a package: its name shadows the standard
library `collections`.
"""
from __future__ import annotations

import datetime as dt
from pathlib import Path

import duckdb

DB = Path(__file__).resolve().parents[1] / "build" / "collections.duckdb"
AS_OF_DEFAULT = dt.date(2026, 10, 31)


def connect(db: str | Path = DB):
    """Read-only connection. Workstream A is the only writer of this file."""
    return duckdb.connect(str(db), read_only=True)


def _q(name: str, as_of, con):
    as_of = dt.date.fromisoformat(str(as_of)) if as_of is not None else AS_OF_DEFAULT
    own = con is None
    con = con or connect()
    try:
        return con.execute(f"SELECT * FROM core.{name}(CAST(? AS DATE))", [as_of]).df()
    finally:
        if own:
            con.close()


def invoice_state(as_of=AS_OF_DEFAULT, con=None):
    return _q("invoice_state", as_of, con)


def unapplied_receipts(as_of=AS_OF_DEFAULT, con=None):
    return _q("unapplied_receipts", as_of, con)


def tickets(as_of=AS_OF_DEFAULT, con=None):
    return _q("tickets", as_of, con)


def customer_pay_history(as_of=AS_OF_DEFAULT, con=None):
    return _q("customer_pay_history", as_of, con)


def recon_results(con=None):
    own = con is None
    con = con or connect()
    try:
        return con.execute("SELECT * FROM core.recon_results ORDER BY check_id").df()
    finally:
        if own:
            con.close()
