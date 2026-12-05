"""Payment plans: read a plan schedule CSV so reminders stay off while instalments arrive on time.

    python collections/plans.py import path/to/plans.csv [--user "Ravi Quill"]    # checks it, copies it to state/
    python collections/plans.py check  path/to/plans.csv                        # checks only, prints the schedule

CSV columns: customer_id, instalment_due_date (YYYY-MM-DD), amount. One row per instalment.
No plan sheet exists in the data room (processes.md: plans are logged in a spreadsheet nobody exported), so
the only file in the repo is the made-up fixtures/payment_plans_example.csv used by the tests.

What the engine does with an imported plan (engine.FACTS_SQL, rules HOLD_PAYMENT_PLAN and REVIEW_PLAN_MISSED):
  * from config plan_lookback_days before the first instalment until the last one, every unpaid invoice of the
    customer is held (no reminder, no call) while the instalments arrive on time;
  * an instalment is on time when the customer's payments received from the plan start up to its due date plus
    plan_grace_days (3) cover every instalment up to and including it (matched against applied payments and
    unapplied receipts C's matcher points at the customer);
  * a missed instalment is a review item for Marcus, never a send. He keeps the plan (plan_miss_reviewed) or ends
    it (plan_ended), both written to the action log.
  * length (review 2026-12-04): collections_policy.md, "Payment plans: the VP Finance can approve up to 90 days.
    Longer needs the CFO role, currently held by the CEO." A plan longer than config plan_vp_max_days (90) from
    its first to its last instalment, or from the day it was agreed (optional agreed_on column) to its last
    instalment, is flagged approval_label() ("over 90 days: needs CFO approval (currently the CEO)" at the
    default; the number follows plan_vp_max_days) and listed on Dana's screen until she logs plan_approved
    (item_key planapproval:<customer_id>).
  * who imported it: --user, else the COLLECTIONS_USER environment variable, else config cli_user. With none of
    them the import is refused: the log never guesses a name (review G, finding 9). Over 90 days the policy also needs the CFO role; Dana takes it there.
Every count and sum here is a DuckDB query; Python only reads arguments and prints.
"""
from __future__ import annotations

import argparse
import datetime as dt
import shutil
import sys
from pathlib import Path

import duckdb
import pandas as pd

HERE = Path(__file__).resolve().parent
TOOL = HERE.parent
if str(HERE) not in sys.path:
    sys.path.insert(0, str(HERE))

COLS = ["customer_id", "instalment_due_date", "amount"]
OPTIONAL = ["agreed_on"]   # the day the plan was agreed; a plan counts its length from here when it is earlier


def approval_label(max_days: int | None = None) -> str:
    """The flag on a plan longer than the VP Finance may approve; the number is config plan_vp_max_days."""
    return f"over {vp_max_days() if max_days is None else int(max_days)} days: needs CFO approval (currently the CEO)"

DEFAULT_DEST = TOOL / "state" / "payment_plans.csv"
FIXTURE = TOOL / "fixtures" / "payment_plans_example.csv"


def empty() -> pd.DataFrame:
    return pd.DataFrame({"customer_id": pd.Series(dtype=str),
                         "instalment_due_date": pd.Series(dtype="datetime64[ns]"),
                         "amount": pd.Series(dtype=float)})


def read(path: Path | str) -> pd.DataFrame:
    """Read and type a plan CSV in DuckDB. Raises ValueError with every problem found."""
    path = Path(path)
    if not path.exists():
        raise ValueError(f"no plan file at {path}")
    m = duckdb.connect()
    try:
        raw = m.execute("SELECT * FROM read_csv(?, header = true, all_varchar = true)", [str(path)]).df()
        missing = [c for c in COLS if c not in raw.columns]
        if missing:
            raise ValueError(f"{path.name}: missing column(s) {', '.join(missing)}; need {', '.join(COLS)}")
        m.register("r", raw)
        bad = m.execute("""
            SELECT row_number() OVER () + 1 AS line, customer_id, instalment_due_date, amount FROM r
            QUALIFY coalesce(trim(customer_id), '') = ''
               OR try_cast(instalment_due_date AS DATE) IS NULL
               OR coalesce(try_cast(amount AS DOUBLE), 0) <= 0""").df()
        if len(bad):
            lines = ", ".join(str(x) for x in bad.line.head(10))
            raise ValueError(f"{path.name}: {len(bad)} bad row(s) (blank customer, bad date or amount not above 0) "
                             f"at line(s) {lines}")
        dup = m.execute("""SELECT customer_id, instalment_due_date FROM r GROUP BY ALL HAVING count(*) > 1""").df()
        if len(dup):
            raise ValueError(f"{path.name}: the same customer and due date appear twice ({dup.iloc[0].customer_id} "
                             f"{dup.iloc[0].instalment_due_date})")
        if "agreed_on" in raw.columns:
            bad = m.execute("""SELECT count(*) FROM r WHERE coalesce(trim(agreed_on), '') <> ''
                               AND try_cast(agreed_on AS DATE) IS NULL""").fetchone()[0]
            if bad:
                raise ValueError(f"{path.name}: {bad} row(s) with an agreed_on that is not a date")
        agreed = ", try_cast(nullif(trim(agreed_on), '') AS DATE) AS agreed_on" if "agreed_on" in raw.columns else ""
        return m.execute(f"""SELECT trim(customer_id) AS customer_id, CAST(instalment_due_date AS DATE) AS instalment_due_date,
                                   CAST(amount AS DOUBLE) AS amount{agreed} FROM r ORDER BY 1, 2""").df()
    finally:
        m.close()


def load(path: Path | str | None = None) -> pd.DataFrame:
    """The imported plans the engine uses. No file (the normal case today) = no plans."""
    path = Path(path) if path else DEFAULT_DEST
    if not path.exists():
        return empty()
    return read(path)


def unknown_customers(plans: pd.DataFrame, con) -> list[str]:
    m = duckdb.connect()
    try:
        m.register("p", plans)
        m.register("c", con.execute("SELECT customer_id FROM raw.customers_customers").df())
        return [r[0] for r in m.execute("SELECT DISTINCT customer_id FROM p WHERE customer_id NOT IN "
                                        "(SELECT customer_id FROM c) ORDER BY 1").fetchall()]
    finally:
        m.close()


def vp_max_days(cfg: dict | None = None) -> int:
    """Longest plan the VP Finance may approve (collections_policy.md: up to 90 days). Config plan_vp_max_days."""
    if cfg is None:
        import yaml  # noqa: PLC0415
        cfg = yaml.safe_load((HERE / "config.yaml").read_text()) or {}
    return int(cfg.get("plan_vp_max_days", 90))


SUMMARY_SQL = """
SELECT customer_id, count(*) AS instalments, sum(amount) AS total,
       min(instalment_due_date) AS first_due, max(instalment_due_date) AS last_due,
       min(agreed_on) AS agreed_on,
       datediff('day', min(instalment_due_date), max(instalment_due_date)) AS span_days,
       datediff('day', least(min(instalment_due_date), coalesce(min(agreed_on), min(instalment_due_date))),
                max(instalment_due_date)) AS length_days,
       datediff('day', least(min(instalment_due_date), coalesce(min(agreed_on), min(instalment_due_date))),
                max(instalment_due_date)) > CAST($max_days AS INTEGER) AS needs_vp_approval,
       CASE WHEN datediff('day', least(min(instalment_due_date), coalesce(min(agreed_on), min(instalment_due_date))),
                          max(instalment_due_date)) > CAST($max_days AS INTEGER)
            THEN $label || ': ' || datediff('day', least(min(instalment_due_date),
                                            coalesce(min(agreed_on), min(instalment_due_date))), max(instalment_due_date))
                 || ' days, policy allows up to ' || CAST($max_days AS INTEGER)
                 || ' on VP Finance approval; longer needs the CFO role (held by the CEO)' END AS approval_note
FROM p GROUP BY 1 ORDER BY 1
"""


def summary(plans: pd.DataFrame, cfg: dict | None = None) -> pd.DataFrame:
    """One row per customer plan: instalments, total, dates, length in days and the VP Finance approval flag."""
    m = duckdb.connect()
    try:
        p = plans if "agreed_on" in plans.columns else plans.assign(agreed_on=pd.Series([pd.NaT] * len(plans),
                                                                                      dtype="datetime64[ns]"))
        m.register("p", p)
        n = vp_max_days(cfg)
        return m.execute(SUMMARY_SQL, dict(max_days=n, label=approval_label(n))).df()
    finally:
        m.close()


def approvals(plans: pd.DataFrame, cleared_keys=(), cfg: dict | None = None) -> pd.DataFrame:
    """Plans that need VP Finance approval and that Dana has not approved yet (action plan_approved,
    item_key planapproval:<customer_id>). Shown on Dana's screen."""
    s = summary(plans, cfg)
    m = duckdb.connect()
    try:
        m.register("s", s)
        m.register("c", pd.DataFrame({"item_key": pd.Series(list(cleared_keys), dtype=object)}))
        return m.execute("""SELECT 'planapproval:' || customer_id AS item_key, * FROM s
                            WHERE needs_vp_approval AND 'planapproval:' || customer_id NOT IN (SELECT item_key FROM c)
                            ORDER BY length_days DESC, customer_id""").df()
    finally:
        m.close()


def import_csv(src: Path | str, user: str, dest: Path | str | None = None, con=None) -> pd.DataFrame:
    """Check a plan CSV against the customers export, copy it to state/ and log the import in the action log."""
    import core_views  # noqa: PLC0415
    import queue_data as q  # noqa: PLC0415
    plans = read(src)
    own = con is None
    con = con or core_views.connect()
    try:
        unk = unknown_customers(plans, con)
    finally:
        if own:
            con.close()
    if unk:
        raise ValueError(f"unknown customer id(s): {', '.join(unk[:10])}")
    dest = Path(dest) if dest else DEFAULT_DEST
    dest.parent.mkdir(parents=True, exist_ok=True)
    shutil.copyfile(src, dest)
    s = summary(plans)
    long_ = int((s.needs_vp_approval == True).sum())  # noqa: E712 (count of a DuckDB boolean column)
    q.log_action(dt.date.today(), "plans:import", "plans_imported", user, None,
                 f"{Path(src).name}: {len(s)} customer(s), {len(plans)} instalment(s)"
                 + (f", {long_} {approval_label()}" if long_ else ""))
    return s


def cli_user(given: str | None = None) -> str | None:
    """The user a CLI run logs: --user, else the COLLECTIONS_USER environment variable, else config cli_user."""
    import os  # noqa: PLC0415
    import yaml  # noqa: PLC0415
    cfg = yaml.safe_load((HERE / "config.yaml").read_text()) or {}
    for v in (given, os.environ.get("COLLECTIONS_USER"), cfg.get("cli_user")):
        if str(v or "").strip():
            return str(v).strip()
    return None


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("cmd", choices=["import", "check"])
    ap.add_argument("csv")
    ap.add_argument("--user", default=None, help="who is importing (else COLLECTIONS_USER, else config cli_user)")
    a = ap.parse_args(argv)
    if a.cmd == "import":
        a.user = cli_user(a.user)
        if not a.user:
            print("Not imported: say who is importing (--user, COLLECTIONS_USER or config cli_user).")
            return 1
    try:
        s = import_csv(a.csv, a.user) if a.cmd == "import" else summary(read(a.csv))
    except ValueError as e:
        print(f"Not imported: {e}")
        return 1
    print(s.to_string(index=False))
    for r in s[s.needs_vp_approval == True].itertuples():  # noqa: E712
        print(f"{r.customer_id}: {r.approval_note}. Listed on Dana's screen.")
    if a.cmd == "import":
        print(f"Imported to {DEFAULT_DEST}. Reminders to these accounts stay off while instalments arrive on time.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
