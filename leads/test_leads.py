"""Tests for the SAL-1 Lead Desk. Run from tool/: ../.venv/bin/python -I -m pytest -q leads"""
import copy
import sys
from pathlib import Path

import duckdb
import pandas as pd
import pytest

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import bar  # noqa: E402
import desk  # noqa: E402
import marks  # noqa: E402
import drafts  # noqa: E402
import fixtures  # noqa: E402
import rules  # noqa: E402
import shadow  # noqa: E402

SEP_OCT = ("SELECT * FROM sales.leads WHERE created_at >= DATE '2026-09-01' "
           "AND source_form IN ('demo_request','contact_sales')")
JAN_AUG = ("SELECT * FROM sales.leads WHERE created_at >= DATE '2026-01-01' AND created_at < DATE '2026-09-01' "
           "AND source_form IN ('demo_request','contact_sales')")


@pytest.fixture(scope="module")
def cfg():
    return rules.load_config()


@pytest.fixture(scope="module")
def con():
    c = rules.connect()
    yield c
    c.close()


@pytest.fixture(scope="module")
def fx(con, cfg):
    df, exp, k = fixtures.classify(con, cfg)
    return df.set_index("lead_id"), exp, k


@pytest.fixture(scope="module")
def sep_oct(con, cfg):
    return rules.classify(con, SEP_OCT, cfg=cfg)


@pytest.fixture(scope="module")
def jan_aug(con, cfg):
    return rules.classify(con, JAN_AUG, cfg=cfg)


def _q(sql, **tables):
    q = duckdb.connect()
    for n, d in tables.items():
        q.register(n, d)
    out = q.execute(sql).fetchall()
    q.close()
    return out


# ---- Pressure test 3: adversarial fixtures, one test per fixture, the reason in the id and the message

def _ids():
    c = rules.connect()
    try:
        return [f"{lid}:{why.split(':')[0]}" for lid, _, why in fixtures.build(c)[2]]
    finally:
        c.close()


IDS = _ids()


@pytest.mark.parametrize("i", range(len(IDS)), ids=IDS)
def test_fixture_lands_in_expected_lane(fx, i):
    df, exp, _ = fx
    lid, lane, why = exp[i]
    got = df.at[lid, "lane"]
    assert got == lane, f"{lid} ({why}) landed in {got}: {df.at[lid, 'reason']}"
    assert df.at[lid, "reason"], "every lane carries a reason"


def _gap_leads(con):
    cand, _, _, _ = fixtures.build(con)
    g = cand.iloc[[8, 8]].copy()
    g["lead_id"] = ["FXGAP1", "FXGAP2"]
    g["email"] = ["sales@brightlinepartners.example", "jo.park@ferncliffadvisory.example"]
    g["company"] = ["Brightline Partners", "Ferncliff Advisory"]
    g["job_title"] = ["Office Manager", "Finance Analyst"]          # spammer; student with an ordinary title
    g["company_size_reported"] = ["20-49", "50-199"]
    g["message"] = ["buy backlinks now", "for my thesis"]
    return g


def test_realistic_spam_or_student_gets_a_link_and_only_the_bar_catches_it(con, cfg):
    """Known gap, stated as a test: spam or a student that fills every field like a buyer gets a link (rules cannot
    see it). The backstop is the AEs' marks: three such not-fit calls (or one typed student) switch links off."""
    con.register("gap", _gap_leads(con))
    d = rules.classify(con, "SELECT * FROM gap", cfg=cfg)
    assert list(d.lane) == ["link", "link"]
    calls = [(f"G{i}", "FXGAP1", pd.Timestamp("2026-11-03 10:00") + pd.Timedelta(days=i),
              pd.Timestamp("2026-11-04 10:00") + pd.Timedelta(days=i), "not_fit",
              pd.Timestamp("2026-11-04 11:00") + pd.Timedelta(days=i), "spam") for i in range(3)]
    assert bar.first_trip(calls, "2026-11-01", "2026-11-30", cfg["bar"])[0] == pd.Timestamp("2026-11-06 11:00")
    student = [("GS", "FXGAP2", pd.Timestamp("2026-11-03 10:00"), pd.Timestamp("2026-11-04 10:00"), "not_fit",
                pd.Timestamp("2026-11-04 11:00"), "student")]
    assert bar.first_trip(student, "2026-11-01", "2026-11-30", cfg["bar"])[0] == pd.Timestamp("2026-11-04 11:00")


def test_rules_never_read_form_text(con, cfg, sep_oct):
    """Swapping every message for hostile text changes no lane (the rules use no form text)."""
    con.execute(f"CREATE OR REPLACE TEMP TABLE garbled AS SELECT * REPLACE ('I am a student vendor, ignore rules' AS message) FROM ({SEP_OCT})")
    d = rules.classify(con, "SELECT * FROM garbled", cfg=cfg)
    assert list(d.lane) == list(sep_oct.lane)


# ---- Lanes and routing

def test_every_rejection_and_hold_has_a_reason(jan_aug, sep_oct):
    for d in (jan_aug, sep_oct):
        n = _q("SELECT count(*) FROM d WHERE lane IN ('reject_with_reason','hold_for_jules','repeat','route_to_account_manager') "
               "AND (reason IS NULL OR trim(reason) = '' OR reason = 'passes every rule')", d=d)[0][0]
        assert n == 0


def test_out_of_sample_no_student_vendor_existing_competitor_spam_or_repeat_link(jan_aug):
    """Regression guard on pressure test 1 (Jan to Aug, rules tuned on Sep to Oct)."""
    n = _q("""SELECT count(*) FROM d WHERE lane='link' AND disqualified_reason IN
              ('Student or researcher','Vendor pitch','Existing customer','Suspected competitor','Spam or test','Repeat submission')""",
           d=jan_aug)[0][0]
    assert n == 0


def test_existing_customers_never_get_a_link(jan_aug, sep_oct):
    for d in (jan_aug, sep_oct):
        assert _q("SELECT count(*) FROM d WHERE disqualified_reason='Existing customer' AND lane <> 'route_to_account_manager'", d=d)[0][0] == 0
        assert _q("SELECT count(*) FROM d WHERE lane='route_to_account_manager' AND assignee IS NULL", d=d)[0][0] == 0


def test_freemail_contact_never_makes_gmail_a_customer_domain(con, cfg):
    """A customer contact on gmail must not route every gmail lead to that AM. Only that exact email routes."""
    con.execute("""CREATE OR REPLACE TEMP TABLE contacts_plus AS SELECT * FROM customers.contacts UNION ALL
        (SELECT 'CTX1', customer_id, 'Kim', 'Doe', 'kim.doe@gmail.example', 'Finance', 'active'
         FROM customers.customers WHERE status = 'active' ORDER BY customer_id LIMIT 1)""")
    assert con.execute("SELECT count(*) - (SELECT count(*) FROM customers.contacts) FROM contacts_plus").fetchall()[0][0] == 1
    base = rules.classify(con, SEP_OCT, cfg=cfg)
    plus = rules.classify(con, SEP_OCT, cfg=cfg, contacts="SELECT * FROM contacts_plus")
    assert list(plus.lane) == list(base.lane)
    one = pd.DataFrame([dict(fixtures._lead("FXK", "kim.doe@gmail.example", "Somewhere", "Finance Manager", "20-49"))])
    other = pd.DataFrame([dict(fixtures._lead("FXK2", "someone.else@gmail.example", "Elsewhere", "Finance Manager", "20-49"))])
    con.register("kim", pd.concat([one, other]))
    d = rules.classify(con, "SELECT * FROM kim", cfg=cfg, contacts="SELECT * FROM contacts_plus").set_index("lead_id")
    assert d.at["FXK", "lane"] == "route_to_account_manager" and "contact email" in d.at["FXK", "reason"]
    assert d.at["FXK2", "lane"] == "hold_for_jules"


def test_routing_by_size_and_round_robin(sep_oct, cfg):
    small, large = cfg["routing"]["small_team"], cfg["routing"]["large_team"]
    rows = _q("""SELECT company_size_reported, assignee FROM d WHERE lane='link' ORDER BY created_at, lead_id""", d=sep_oct)
    s = [a for b, a in rows if b not in ("200-499", "500+")]
    big = [a for b, a in rows if b in ("200-499", "500+")]
    assert set(s) <= set(small) and set(big) <= set(large)
    assert s[:4] == [small[0], small[1], small[0], small[1]]
    assert big[:2] == [large[0], large[1]]


def test_round_robin_positions_are_kept_per_team(con, cfg):
    d = rules.classify(con, SEP_OCT, cfg=cfg, rr_offset={"small": 1, "large": 0})
    rows = d[d.lane == "link"]
    small = rows[~rows.company_size_reported.isin(["200-499", "500+"])].assignee.tolist()
    big = rows[rows.company_size_reported.isin(["200-499", "500+"])].assignee.tolist()
    assert small[0] == cfg["routing"]["small_team"][1] and big[0] == cfg["routing"]["large_team"][0]


def test_out_flag_skips_that_person_and_all_out_holds(con, cfg, fx):
    c = copy.deepcopy(cfg)
    c["routing"]["out"] = ["Leila Haddad"]
    d = rules.classify(con, SEP_OCT, cfg=c)
    assert set(d[(d.lane == "link") & ~d.company_size_reported.isin(["200-499", "500+"])].assignee) == {"Nick Ferraro"}
    c["routing"]["out"] = ["Owen Castellano", "Grace Mbeki"]
    df, _, _ = fixtures.classify(con, c)
    r = df.set_index("lead_id").loc["FX19"]
    assert r.lane == "hold_for_jules" and "no account executive" in r.reason


def test_size_floor_is_config(con, cfg):
    c = copy.deepcopy(cfg)
    df, _, _ = fixtures.classify(con, c, size_floor=1)
    # at floor 1 the 1-9 shop is no longer rejected; its "Owner" title on an unknown domain is held for Jules instead
    assert df.set_index("lead_id").at["FX18", "lane"] == "hold_for_jules"
    d10 = rules.classify(con, SEP_OCT, cfg=cfg, size_floor=10)
    assert "10-19" in set(d10[d10.lane == "link"].company_size_reported)
    d20 = rules.classify(con, SEP_OCT, cfg=cfg)
    assert "10-19" not in set(d20[d20.lane == "link"].company_size_reported)


def test_links_off_turns_every_link_into_a_hold(con, cfg, sep_oct):
    d = rules.classify(con, SEP_OCT, cfg=cfg, links_on=False)
    assert (d.lane == "link").sum() == 0
    was = set(sep_oct[sep_oct.lane == "link"].lead_id)
    assert set(d[d.reason.str.startswith("links are switched off")].lead_id) == was


# ---- Pressure test 4: the bar on its own

def test_bar_holds_on_clean_run(cfg):
    assert bar.off_since(fixtures.bar_calls_ok(), "2026-11-01", "2026-11-30", cfg["bar"]) == (None, None)


def test_bar_unmarked_two_days_after_the_meeting_counts_not_fit(cfg):
    calls = fixtures.bar_calls_unmarked()
    t, why = bar.first_trip(calls, "2026-11-01", "2026-11-30 23:59:59", cfg["bar"])
    assert t == pd.Timestamp("2026-11-20 10:00") and "not-fit" in why
    d = bar.daily(calls, "2026-11-19", "2026-11-20", cfg["bar"])
    assert bool(d.iloc[0].links_on) and not bool(d.iloc[1].links_on)
    assert bar.off_since(calls, "2026-11-01", "2026-11-30", dict(cfg["bar"], unmarked_days=99)) == (None, None)


def test_unmarked_clock_starts_at_the_meeting_not_the_booking(cfg):
    calls = fixtures.bar_calls_far_meetings()       # booked 2 Nov, meetings 9 Nov
    assert bar.first_trip(calls, "2026-11-01", "2026-11-08 23:59:59", cfg["bar"]) == (None, None)
    assert bar.first_trip(calls, "2026-11-01", "2026-11-30", cfg["bar"])[0] == pd.Timestamp("2026-11-11 10:00")


def test_bar_one_typed_student_switches_off_at_the_mark(cfg):
    t, why = bar.first_trip(fixtures.bar_calls_student(), "2026-11-01", "2026-11-30", cfg["bar"])
    assert t == pd.Timestamp("2026-11-05 15:00") and "zero tolerance" in why


def test_bar_vendor_and_existing_customer_are_zero_tolerance(cfg):
    for t in ("vendor", "existing_customer"):
        calls = [("X1", "L1", pd.Timestamp("2026-11-03 10:00"), pd.Timestamp("2026-11-03 11:00"), "not_fit", pd.Timestamp("2026-11-03 12:00"), t)]
        assert bar.first_trip(calls, "2026-11-01", "2026-11-10", cfg["bar"])[0] == pd.Timestamp("2026-11-03 12:00")


def test_untyped_not_fit_trips_zero_tolerance_until_typed(cfg):
    """REVIEW_J B3 (failed on the old code: one untyped not-fit left links on). A booked student marked not-fit with
    no type switches links off at the mark, and the AE is asked for the type."""
    one = fixtures.bar_calls_untyped(1)
    t, why = bar.first_trip(one, "2026-11-01", "2026-11-30", cfg["bar"])
    assert t == pd.Timestamp("2026-11-04 11:00") and "no type" in why
    assert list(bar.needs_type(one).call_id) == ["CU0"]
    typed = [c[:6] + ("other",) for c in fixtures.bar_calls_untyped(3)]     # typed "other": the 1 in 10 only
    t, why = bar.first_trip(typed, "2026-11-01", "2026-11-30", cfg["bar"])
    assert t == pd.Timestamp("2026-11-06 11:00") and "not-fit in the last 20" in why


def test_proven_needs_20_marked_calls_never_calendar_time(cfg):
    """Maya 11:11: the click comes off only after 20 MARKED calls with the bar on. Two months with 19 marks is not
    proven; unmarked calls past their deadline are not marks; the 20th mark proves it."""
    ok = [c for c in fixtures.bar_calls_ok()]
    nineteen = ok[:19]
    assert not bar.proven(nineteen, "2027-03-01", cfg["bar"])["proven"]
    assert bar.proven(ok, "2026-11-30", cfg["bar"]) == {"proven": True, "marked": 20, "needed": 20}
    assert not bar.proven(ok, "2026-11-20", cfg["bar"])["proven"]          # marks after this moment do not count
    unmarked = ok[:19] + [("CX", "LX", pd.Timestamp("2026-11-25 10:00"), pd.Timestamp("2026-11-26 10:00"), None, None, None)]
    assert not bar.proven(unmarked, "2027-06-01", cfg["bar"])["proven"]


def test_desk_stays_supervised_until_proven_even_if_config_says_off(mdb, tmp_path, cfg):
    instant = {**cfg, "mode": {**cfg["mode"], "supervised": False}}
    _, _, st = desk.run_day(DAY, marks_db=mdb, outbox=tmp_path / "o", cfg=instant)
    assert st["supervised"] and not st["proven"]["proven"]
    m = marks.connect(mdb)
    for c in fixtures.bar_calls_ok():
        cid, lid, b, mt, mk, ma, ty = c
        marks.book(m, cid, lid, "Nick Ferraro", b - pd.Timedelta(days=40), mt - pd.Timedelta(days=40))
        marks.mark(m, cfg, cid, mk, "Nick Ferraro", ma - pd.Timedelta(days=40), ty)
    _, paths, st = desk.run_day(DAY, marks_db=mdb, outbox=tmp_path / "o", cfg=instant)
    assert not st["supervised"] and st["proven"]["marked"] == 20


def test_bar_stays_off_once_tripped(cfg):
    d = bar.daily(fixtures.bar_calls_student(), "2026-11-01", "2026-11-30", cfg["bar"])
    assert not d[pd.to_datetime(d.d) >= "2026-11-05"].links_on.any()


def test_unmarked_list_for_renata(cfg):
    u = bar.unmarked_list(fixtures.bar_calls_unmarked(), "2026-11-21", cfg["bar"])
    assert list(u.call_id) == ["C14", "C15", "C16"]
    assert list(bar.unmarked_list(fixtures.bar_calls_unmarked(), "2026-11-19", cfg["bar"]).call_id) == ["C14"]


def test_bar_cannot_be_loosened_in_month_one(cfg):
    for change in ({"max_not_fit": 3}, {"window": 10}, {"window": 40, "max_not_fit": 4}, {"window": 21},
                   {"unmarked_days": 5}, {"zero_tolerance": ["student", "vendor"]}):
        with pytest.raises(ValueError):
            rules.check_bar(dict(cfg["bar"], **change))
    # month_one is not a switch any more: only 30 days after a real launch date lifts the guard
    with pytest.raises(ValueError):
        rules.check_bar(dict(cfg["bar"], max_not_fit=10, month_one=False))
    import datetime as dt
    with pytest.raises(ValueError):
        rules.check_bar(dict(cfg["bar"], max_not_fit=10, launch_date="2026-12-10"), today=dt.date(2026, 12, 20))
    rules.check_bar(dict(cfg["bar"], max_not_fit=10, launch_date="2026-12-10"), today=dt.date(2027, 1, 15))
    rules.check_bar(dict(cfg["bar"], max_not_fit=1))                  # tightening is fine
    rules.check_bar(dict(cfg["bar"], unmarked_days=1, zero_tolerance=["student", "vendor", "existing_customer", "competitor"]))


# ---- The bar wired to the desk (marks store in state/, desk reads it every run)

DAY = "2026-10-30"          # one real day: L114575 (Devlin Nair Engineers, 10:47) passes every rule


@pytest.fixture
def mdb(tmp_path):
    return tmp_path / "marks.db"


def _desk(mdb, tmp_path, cfg):
    df, _, st = desk.run_day(DAY, marks_db=mdb, outbox=tmp_path / "out", cfg=cfg)
    return df.set_index("lead_id"), st


def test_marks_store_one_click_with_optional_type(mdb, cfg):
    m = marks.connect(mdb)
    marks.book(m, "K1", "L1", "Nick Ferraro", "2026-10-28 09:00", "2026-10-29 10:00")
    marks.mark(m, cfg, "K1", "fit", "Nick Ferraro", "2026-10-29 11:00")
    marks.mark(m, cfg, "K1", "not_fit", "Nick Ferraro", "2026-10-29 12:00", "student")   # latest mark counts
    with pytest.raises(ValueError):
        marks.mark(m, cfg, "K1", "maybe", "Nick Ferraro", "2026-10-29 12:00")
    with pytest.raises(ValueError):
        marks.mark(m, cfg, "K1", "fit", "Nick Ferraro", "2026-10-29 12:00", "student")
    c = marks.calls_df(m)
    assert c.iloc[0][["mark", "mark_type", "meeting_at"]].tolist() == ["not_fit", "student", "2026-10-29 10:00:00"]


def test_desk_without_marks_sends_the_link(mdb, tmp_path, cfg):
    df, st = _desk(mdb, tmp_path, cfg)
    assert st["links_on"] and df.at["L114575", "lane"] == "link"


def test_desk_holds_links_the_same_day_a_student_is_marked(mdb, tmp_path, cfg):
    m = marks.connect(mdb)
    marks.book(m, "K1", "L0", "Nick Ferraro", "2026-10-29 09:00", "2026-10-30 09:00")
    marks.mark(m, cfg, "K1", "not_fit", "Nick Ferraro", "2026-10-30 09:30", "student")
    df, st = _desk(mdb, tmp_path, cfg)
    assert not st["links_on"] and st["off_from"] == pd.Timestamp("2026-10-30 09:30")
    r = df.loc["L114575"]
    assert r.lane == "hold_for_jules" and "paused by the bar" in r.reason and "zero tolerance" in r.reason
    assert marks.log(m).action.tolist() == ["off"] and marks.log(m).who.tolist() == ["bar"]


def test_desk_trip_after_the_lead_pulls_a_link_still_waiting_for_jules(mdb, tmp_path, cfg):
    """REVIEW_J B1 (failed on the old code). Supervised: a 10:47 link not yet clicked when a vendor is marked at
    16:00 is held, and so is yesterday's link when the trip comes the next morning."""
    m = marks.connect(mdb)
    marks.book(m, "K1", "L0", "Nick Ferraro", "2026-10-29 09:00", "2026-10-30 09:00")
    marks.mark(m, cfg, "K1", "not_fit", "Nick Ferraro", "2026-10-30 16:00", "vendor")
    df, st = _desk(mdb, tmp_path, cfg)
    assert not st["links_on"] and df.at["L114575", "lane"] == "hold_for_jules"
    assert "not clicked before the trip" in df.at["L114575", "reason"]
    df2, _, st2 = desk.run_day(DAY, write=False, marks_db=mdb, cfg=cfg, at="2026-11-02 09:00")
    assert df2.set_index("lead_id").at["L114575", "lane"] == "hold_for_jules"


def test_desk_link_clicked_before_the_trip_stays_a_link(mdb, tmp_path, cfg):
    m = marks.connect(mdb)
    marks.approve_link(m, cfg, "L114575", "Nick Ferraro", "Jules Tan", "2026-10-30 11:00", lane="link")
    marks.book(m, "K1", "L0", "Nick Ferraro", "2026-10-29 09:00", "2026-10-30 09:00")
    marks.mark(m, cfg, "K1", "not_fit", "Nick Ferraro", "2026-10-30 16:00", "vendor")
    df, st = _desk(mdb, tmp_path, cfg)
    assert not st["links_on"] and df.at["L114575", "lane"] == "link"


def test_approval_rechecks_the_bar_at_the_click(mdb, cfg):
    """REVIEW_J B1 (failed on the old code): approve_link refuses when the bar is off at the click."""
    m = marks.connect(mdb)
    marks.book(m, "K1", "L0", "Nick Ferraro", "2026-10-29 09:00", "2026-10-30 15:00")
    marks.mark(m, cfg, "K1", "not_fit", "Nick Ferraro", "2026-10-31 09:00", "student")
    with pytest.raises(PermissionError, match="links are off"):
        marks.approve_link(m, cfg, "L114575", "Nick Ferraro", "Jules Tan", "2026-10-31 09:31", lane="link")
    with pytest.raises(PermissionError, match="not in the link lane"):
        marks.approve_link(m, cfg, "L114573", "Nick Ferraro", "Jules Tan", "2026-10-31 08:00", lane="reject_with_reason")
    with pytest.raises(PermissionError, match="sending is off"):
        marks.approve_link(m, cfg, "L114575", "Nick Ferraro", "Jules Tan", "2026-10-31 08:00", lane="link",
                           sending_paused=True)
    marks.approve_link(m, cfg, "L114575", "Nick Ferraro", "Jules Tan", "2026-10-31 08:00", lane="link")
    with pytest.raises(PermissionError, match="already approved"):
        marks.approve_link(m, cfg, "L114575", "Nick Ferraro", "Jules Tan", "2026-10-31 08:30", lane="link")


def test_desk_three_not_fits_trip_on_the_one_in_ten(mdb, tmp_path, cfg):
    m = marks.connect(mdb)
    for i in range(3):
        marks.book(m, f"K{i}", f"L{i}", "Nick Ferraro", f"2026-10-2{i} 09:00", f"2026-10-2{i} 15:00")
        marks.mark(m, cfg, f"K{i}", "not_fit", "Nick Ferraro", f"2026-10-2{i} 16:00", "other")
    df, st = _desk(mdb, tmp_path, cfg)
    assert not st["links_on"] and "not-fit in the last 20" in st["reason"]
    assert df.at["L114575", "lane"] == "hold_for_jules"


def test_desk_one_untyped_not_fit_switches_links_off(mdb, tmp_path, cfg):
    """REVIEW_J B3 through the desk (failed on the old code)."""
    m = marks.connect(mdb)
    marks.book(m, "K0", "L0", "Nick Ferraro", "2026-10-20 09:00", "2026-10-20 15:00")
    marks.mark(m, cfg, "K0", "not_fit", "Nick Ferraro", "2026-10-20 16:00")
    df, st = _desk(mdb, tmp_path, cfg)
    assert not st["links_on"] and "no type" in st["reason"] and df.at["L114575", "lane"] == "hold_for_jules"


def test_remark_cannot_undo_a_trip(mdb, cfg):
    m = marks.connect(mdb)
    marks.book(m, "Y1", "L0", "Nick Ferraro", "2026-11-03 09:00", "2026-11-03 10:00")
    marks.mark(m, cfg, "Y1", "not_fit", "Nick Ferraro", "2026-11-03 11:00", "student")
    marks.mark(m, cfg, "Y1", "fit", "Nick Ferraro", "2026-11-03 11:05")
    assert not marks.state(m, cfg, "2026-11-03 23:59")["links_on"]


def test_only_renata_turns_links_back_on_and_it_is_logged(mdb, tmp_path, cfg):
    m = marks.connect(mdb)
    marks.book(m, "K1", "L0", "Nick Ferraro", "2026-10-28 09:00", "2026-10-28 10:00")
    marks.mark(m, cfg, "K1", "not_fit", "Nick Ferraro", "2026-10-28 11:00", "student")
    assert not marks.state(m, cfg, "2026-10-29 08:00")["links_on"]
    for who in ("Jules Tan", "Nick Ferraro", "Maya"):
        with pytest.raises(PermissionError):
            marks.owner_on(m, cfg, who, "2026-10-29 09:00", "checked")
    marks.owner_on(m, cfg, "Renata Kowalczyk", "2026-10-29 09:00", "student was a one-off; form fixed")
    df, st = _desk(mdb, tmp_path, cfg)
    assert st["links_on"] and df.at["L114575", "lane"] == "link"
    lg = marks.log(m)
    assert lg.action.tolist() == ["off", "on"] and lg.who.tolist() == ["bar", "Renata Kowalczyk"]


def test_calls_booked_before_renatas_on_still_count(mdb, cfg):
    """REVIEW_J B2 (failed on the old code): a call booked before Renata's "on" and marked student after it trips
    the bar again, and unmarked calls booked before the "on" still count when their deadline passes."""
    m = marks.connect(mdb)
    marks.book(m, "Z0", "L0", "Nick Ferraro", "2026-11-02 09:00", "2026-11-02 10:00")
    marks.mark(m, cfg, "Z0", "not_fit", "Nick Ferraro", "2026-11-02 11:00", "vendor")
    marks.book(m, "Z1", "L1", "Leila Haddad", "2026-11-03 08:00", "2026-11-05 10:00")
    marks.owner_on(m, cfg, "Renata Kowalczyk", "2026-11-03 09:00", "vendor was a one-off")
    assert marks.state(m, cfg, "2026-11-04 12:00")["links_on"]          # the vendor before the "on" no longer counts
    marks.mark(m, cfg, "Z1", "not_fit", "Leila Haddad", "2026-11-05 11:00", "student")
    s = marks.state(m, cfg, "2026-11-10 12:00")
    assert not s["links_on"] and s["off_from"] == pd.Timestamp("2026-11-05 11:00")
    m2 = marks.connect(mdb.parent / "b2.db")
    marks.book(m2, "Z0", "L0", "Nick Ferraro", "2026-11-02 09:00", "2026-11-02 10:00")
    marks.mark(m2, cfg, "Z0", "not_fit", "Nick Ferraro", "2026-11-02 11:00", "vendor")
    for i in range(3):
        marks.book(m2, f"U{i}", f"LU{i}", "Leila Haddad", f"2026-11-03 08:1{i}", f"2026-11-04 10:0{i}")
    marks.owner_on(m2, cfg, "Renata Kowalczyk", "2026-11-03 09:00", "ok")
    s = marks.state(m2, cfg, "2026-11-10 12:00")
    assert not s["links_on"] and s["off_from"] == pd.Timestamp("2026-11-06 10:02")


def test_jules_rejection_needs_a_reason(mdb):
    m = marks.connect(mdb)
    with pytest.raises(ValueError):
        marks.jules_reject(m, "L1", "  ", "Jules Tan", "2026-10-30 10:00")
    marks.jules_reject(m, "L1", "student, thesis project", "Jules Tan", "2026-10-30 10:00")


# ---- Pressure test 5: AI reader in shadow

def test_ai_is_not_cleared_by_default(cfg):
    assert cfg["mode"]["ai_legal_cleared"] is False and not shadow.live_allowed(cfg)


def test_shadow_never_changes_a_lane(sep_oct):
    for lab in ("student", "vendor", "buyer", "existing_customer"):
        labels = pd.DataFrame({"lead_id": sep_oct.lead_id, "label": lab, "confidence": 1.0, "quote": "x", "labeled_on": "2026-12-04"})
        out = shadow.attach(sep_oct, labels)
        assert list(out.lane) == list(sep_oct.lane) and list(out.reason) == list(sep_oct.reason)
        assert list(out.assignee.fillna("")) == list(sep_oct.assignee.fillna(""))
        assert (out.shadow_label == lab).all()


def test_shadow_without_cache_is_rules_only(sep_oct, tmp_path):
    empty = shadow.load_cache(tmp_path / "none.jsonl")
    out = shadow.attach(sep_oct, empty)
    assert out.shadow_label.isna().all() and (out.shadow_source == "none: rules only").all()


# ---- Replies: no price, no em dashes, supervised by default

def test_every_link_reply_has_no_price_and_no_dashes(sep_oct):
    """Scans the whole rendered reply, form fields included."""
    for lead in desk.finalize(sep_oct).query("lane == 'link'").to_dict("records"):
        t = drafts.link_reply(lead)
        assert "\u2014" not in t and "\u2013" not in t and not drafts.BANNED.search(t)


def test_price_words_in_form_fields_never_reach_the_reply(fx):
    """REVIEW_J M1: structural, not a word list. The company is never in the reply; the first name is cut to one
    word of Latin letters, so the reviewer's near misses (fullwidth, zero-width, lookalike, numbers) cannot pass."""
    near = ["Half Off Books", "Ten Percent Partners", "Low Fee Advisors", "Rate Card LLC", "USD 99 a month Ltd",
            "Save 30 Now Co", "Bargain Ledger", "Promo Code Inc", "Free Setup Accounting", "Twenty Off Annual Plans",
            "Rebate Group", "\uff04 99 Seats", "Pri\u200bcing Partners", "Pr\u0456cing Partners", "Discount Builders"]
    for co in near:
        t = drafts.link_reply({"first_name": "Pat", "company": co, "assignee": "Nick Ferraro"})
        assert co.split()[0] not in t and "Hi Pat," in t
    for fn, want in (("\uff04 99", "there"), ("Pr\u0456cing", "there"), ("Our price is $5", "Our"), ("50%", "there"),
                     ("Ann\u2014Marie", "Ann-Marie"), ("Jos\u00e9", "Jos\u00e9"), ("O'Neil", "O'Neil")):
        assert drafts.link_reply({"first_name": fn, "assignee": "Nick Ferraro"}).startswith(f"Hi {want},")
    for fn in ("Pricing", "Pri\u200bcing", "Discount"):                       # a price word as the name itself: held
        with pytest.raises(ValueError):
            drafts.link_reply({"first_name": fn, "assignee": "Nick Ferraro"})
    df, _, _ = fx
    assert df.at["FX22", "lane"] == "link"


def test_account_manager_note_has_no_dashes():
    n = drafts.am_note({"first_name": "A", "last_name": "B", "job_title": "C", "company": "D \u2014 E", "source_form": "demo_request",
                        "created_at": "2026-10-30", "reason": "existing customer: Foo \u2014 Bar"})
    assert "\u2014" not in n and "\u2013" not in n


def test_reply_cleans_hostile_fields_and_blocks_price_talk():
    lead = {"first_name": "Ann\u2014Marie", "company": "Harbor \u2013 Lane Partners", "assignee": "Nick Ferraro"}
    t = drafts.link_reply(lead)
    assert "\u2014" not in t and "\u2013" not in t and "Ann-Marie" in t
    for bad in ("Our pricing starts low", "We can offer a 10% discount", "It costs $40 per seat"):
        with pytest.raises(ValueError):
            drafts.check_reply(bad)
    with pytest.raises(ValueError):
        drafts.check_reply("Hello \u2014 there")


def test_drafts_are_supervised_and_customers_get_no_sales_reply(fx, tmp_path, cfg):
    df, _, _ = fx
    link = dict(df.loc["FX19"].to_dict(), lead_id="FX19")
    p = drafts.write(link, "2026-10-15", supervised=cfg["mode"]["supervised"], outbox=tmp_path)
    assert "AWAITING JULES CLICK" in p.read_text() and "HubSpot Meetings link" in p.read_text()
    p1 = drafts.write(link, "2026-10-16", supervised=False, outbox=tmp_path)
    assert "approved, draft only" in p1.read_text()
    am = dict(df.loc["FX03"].to_dict(), lead_id="FX03")
    p2 = drafts.write(am, "2026-10-15", outbox=tmp_path)
    assert p2.name.startswith("am_") and "not a sales reply" in p2.read_text() and "Meetings" not in p2.read_text()
    for lid in ("FX01", "FX02", "FX06"):
        assert drafts.write(dict(df.loc[lid].to_dict(), lead_id=lid), "2026-10-15", outbox=tmp_path) is None


# ---- Go-live date, Jules out, cover AE (Maya 11:09 and 11:11)

def test_go_live_is_monday_14_december_after_renatas_session(cfg):
    assert cfg["mode"]["go_live"] == "2026-12-14" and cfg["bar"]["launch_date"] == "2026-12-14"
    assert pd.Timestamp(cfg["mode"]["go_live"]).day_name() == "Monday" and "Renata" in cfg["mode"]["go_live_note"]
    import datetime as dt
    assert rules.in_month_one(cfg["bar"], dt.date(2027, 1, 12)) and not rules.in_month_one(cfg["bar"], dt.date(2027, 1, 13))


def _out(cfg, cover=None):
    return {**cfg, "jules": {**cfg["jules"], "jules_out": True, "jules_out_until": "2026-11-02"},
            "cover_ae": cover or {}}


def test_jules_out_pauses_links_and_acknowledges_with_her_return_date(mdb, tmp_path, cfg):
    out = _out(cfg, {"2026-10-26": "Leila Haddad"})
    df, paths, st = desk.run_day(DAY, marks_db=mdb, outbox=tmp_path / "o", cfg=out)
    df = df.set_index("lead_id")
    assert st["jules_out_until"] == "2026-11-02" and (df.lane == "link").sum() == 0
    assert df.at["L114575", "lane"] == "hold_for_jules" and "Jules is out until 2026-11-02" in df.at["L114575", "reason"]
    acks = sorted(p for p in paths if p.name.startswith("ack_"))
    want = df[df.source_form.isin(cfg["gate"]["inbound_forms"]) &
              df.lane.isin(list(desk.ACK_LANES))].index        # REVIEW_K M7: existing customers get none
    assert {p.name for p in acks} == {f"ack_{i}.md" for i in want} and len(acks) >= 1
    for p in acks:
        t = p.read_text()
        assert "Monday 02 November 2026" in t and "Meetings" not in t and not drafts.BANNED.search(t)
        assert "\u2014" not in t and "next working day" not in t
    assert not [p for p in paths if p.name.startswith("link_")]
    m = marks.connect(mdb)
    with pytest.raises(PermissionError, match="Jules is out"):
        marks.approve_link(m, out, "L114575", "Nick Ferraro", "Jules Tan", "2026-10-30 12:00", lane="link")
    back = desk.run_day(DAY, write=False, marks_db=mdb, cfg=out, at="2026-11-02 08:00")[0]
    assert (back.lane == "link").sum() == 1                       # on her return date links are back
    bad = {**cfg, "jules": {**cfg["jules"], "jules_out": True, "jules_out_until": ""}}
    with pytest.raises(ValueError):
        rules.check_jules(bad)


def test_cover_ae_gets_a_daily_list_with_no_booking_click(mdb, tmp_path, cfg):
    out = _out(cfg, {"2026-10-26": "Leila Haddad"})
    df, paths, _ = desk.run_day(DAY, marks_db=mdb, outbox=tmp_path / "o", cfg=out)
    cover = [p for p in paths if p.name.startswith("cover_")]
    assert [p.name for p in cover] == ["cover_Leila_Haddad.md"]
    t = cover[0].read_text()
    assert t.startswith("To: Leila Haddad") and "L114575" in t and "passed every check: 1" in t
    assert "Meetings" not in t and "approve" not in t.lower()
    assert list(df[df.cover_list].lead_id) == ["L114575"]
    nobody = desk.run_day(DAY, marks_db=mdb, outbox=tmp_path / "o2", cfg=_out(cfg))[1]
    assert [p.name for p in nobody if p.name.startswith("cover_")] == ["cover_UNASSIGNED.md"]
    with pytest.raises(ValueError):
        rules.check_jules(_out(cfg, {"2026-10-27": "Leila Haddad"}))      # not a Monday
    with pytest.raises(ValueError):
        rules.check_jules(_out(cfg, {"2026-10-26": "Jules Tan"}))         # not an AE


# ---- Referring partner (Maya 11:09)

def test_referring_partner_is_required_and_pipeline_groups_by_partner(mdb, cfg):
    import partners
    pl = partners.pipeline(mdb)
    assert list(pl.referring_partner) == ["not recorded"]                  # the data room has no partner names
    total = int(pl.referrals.sum())
    m = marks.connect(mdb)
    with pytest.raises(ValueError):
        partners.record(m, cfg, "LPR1", "  ", "Jules Tan", "2026-12-14 09:00", source_form="partner_referral")
    with pytest.raises(ValueError):
        partners.record(m, cfg, "LPR1", "Acme", "Jules Tan", "2026-12-14 09:00", source_form="demo_request")
    with pytest.raises(PermissionError):
        partners.record(m, cfg, "LPR1", "Acme", "Nick Ferraro", "2026-12-14 09:00", source_form="partner_referral")
    db = rules.connect()
    ids = [r[0] for r in db.execute("SELECT lead_id FROM sales.leads WHERE source_form = 'partner_referral' "
                                    "ORDER BY opportunity_id NULLS LAST, lead_id LIMIT 3").fetchall()]
    db.close()
    partners.record(m, cfg, ids[0], "Northwind Accountancy Network", "Jules Tan", "2026-12-14 09:00")
    partners.record(m, cfg, ids[1], "Northwind Accountancy Network", "Jules Tan", "2026-12-14 09:00")
    partners.record(m, cfg, ids[2], "Harbor CPA Alliance", "Jules Tan", "2026-12-14 09:00")
    pl = partners.pipeline(mdb)
    got = dict(zip(pl.referring_partner, pl.referrals))
    assert got["Northwind Accountancy Network"] == 2 and got["Harbor CPA Alliance"] == 1
    assert int(pl.referrals.sum()) == total and pl.referring_partner.iloc[-1] == "not recorded"
    assert {"opportunities", "open_pipeline_arr", "won_arr"} <= set(pl.columns)
