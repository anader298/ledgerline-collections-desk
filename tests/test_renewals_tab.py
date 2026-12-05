"""Renewals (pilot) tab (COO, 4 Dec 2026): read-only, Dana's view only, behind config renewals_tab_enabled.
Built from build/out/renewals_desk.parquet and renewals_replay.parquet (renewals/desk_tab.ensure on a fresh build).
Writes only to pytest's tmp folders; never sends anything.
"""
import datetime as dt
import sys
from pathlib import Path

import pandas as pd
import pytest

TOOL = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(TOOL / "collections"))
sys.path.insert(0, str(TOOL / "renewals"))
import brief  # noqa: E402
import desk_tab  # noqa: E402
import engine  # noqa: E402
import plans  # noqa: E402
import queue_data as q  # noqa: E402
import replay  # noqa: E402
import risk  # noqa: E402

AS_OF = dt.date(2026, 10, 31)


@pytest.fixture
def scratch(tmp_path, monkeypatch):
    monkeypatch.setattr(q, "STATE", tmp_path)
    monkeypatch.setattr(q, "ACTIONS_DB", tmp_path / "actions.db")
    monkeypatch.setattr(q, "OUTBOX", tmp_path / "outbox")
    monkeypatch.setattr(engine, "ACTIONS_DB", tmp_path / "actions.db")
    monkeypatch.setattr(engine, "load_plans", lambda *a, **k: plans.empty())
    return tmp_path


@pytest.fixture
def fresh(scratch, monkeypatch):
    """A fresh clone: neither renewals file exists until ensure() builds it (in a tmp folder)."""
    out = scratch / "build" / "out"
    for mod, attr, name in ((desk_tab, "DESK", "renewals_desk.parquet"), (brief, "TABLE", "renewals_desk.parquet"),
                            (desk_tab, "REPLAY", "renewals_replay.parquet"), (replay, "OUT", "renewals_replay.parquet")):
        monkeypatch.setattr(mod, attr, out / name)
    monkeypatch.setattr(brief, "BRIEFS", scratch / "outbox" / "renewals")
    return out


# ================================================================ the 10-point usage-fall signal
def test_fell_10pt_follows_the_threshold():
    d = risk.desk(AS_OF)
    assert risk.FALL_POINTS == 0.10
    h = d[d.util_3m_ago.notna() & d.util.notna()]
    assert len(h)
    drop = (h.util_3m_ago - h.util.round(3))
    assert (h[drop >= 0.10 - 1e-9].fell_10pt == True).all()          # noqa: E712
    assert (h[drop < 0.10 - 1e-9].fell_10pt == False).all()           # noqa: E712
    assert d[d.util_3m_ago.isna()].fell_10pt.isna().all()              # no history: no signal, not a "no"


def test_fell_10pt_on_the_replay():
    r = replay.run()   # from the replay itself, not the saved file
    fell = r.band.eq("red") & r.fell_10pt.fillna(False).astype(bool)
    assert (int(fell.sum()), int((fell & r.churned).sum())) == (15, 15)


# ================================================================ data for the tab
def test_fresh_build_creates_both_files_and_the_replay_box(fresh):
    assert desk_tab.replay_box()[0] is None and "missing" in desk_tab.replay_box()[1]
    built = desk_tab.ensure(AS_OF)
    assert sorted(Path(x).name for x in built) == ["renewals_desk.parquet", "renewals_replay.parquet"]
    assert desk_tab.ensure(AS_OF) == []                                     # nothing left to build
    rb, src = desk_tab.replay_box()
    assert src == "build/out/renewals_replay.parquet"
    assert (rb["churned_caught_red"], rb["churned"]) == (28, 35)
    assert (rb["green_churned"], rb["green"]) == (0, 166)
    assert (rb["red_renewed"], rb["red_flags"]) == (41, 69)
    d, src = desk_tab.desk(AS_OF)
    assert src == "build/out/renewals_desk.parquet" and "fell_10pt" in d.columns
    r = desk_tab.rows(d)
    assert list(r.columns[:3]) == ["customer_name", "account_manager", "band"]
    order = r.band.map({"red": 0, "unknown": 1, "amber": 2, "green": 3})
    assert order.is_monotonic_increasing                                   # red first
    assert (r.days_to_renewal <= 90).all()
    am = desk_tab.managers(d)[0]
    assert set(desk_tab.rows(d, am).account_manager) == {am}


def test_desk_falls_back_to_live_when_the_file_is_for_another_morning(fresh):
    desk_tab.ensure(AS_OF)
    d, src = desk_tab.desk(dt.date(2026, 9, 30))
    assert src.startswith("live renewals/risk.desk(2026-09-30)") and len(d)


# ================================================================ who sees it
def test_tab_is_dana_only_and_behind_the_config_switch(monkeypatch):
    assert q._cfg()["renewals_tab_enabled"] is True
    assert q.renewals_tab_visible("Dana Ruiz")
    for who in ("Marcus Bell", "Ravi Quill", "Ana Duarte"):
        assert not q.renewals_tab_visible(who)
    real = q._cfg()
    monkeypatch.setattr(q, "_cfg", lambda: dict(real, renewals_tab_enabled=False))
    assert not q.renewals_tab_visible("Dana Ruiz")


def test_app_renewals_tab_renders_on_a_fresh_build_with_no_buttons(fresh):
    from streamlit.testing.v1 import AppTest  # noqa: PLC0415
    desk_tab.ensure(AS_OF)
    at = AppTest.from_file(str(TOOL / "app.py"), default_timeout=300)
    at.query_params["user"] = "Dana Ruiz"
    at.query_params["screen"] = "renewals"
    at.run()
    assert not at.exception
    assert "Renewals (pilot)" in at.sidebar.radio[0].options
    text = " ".join(m.value for m in at.markdown)
    assert "Pilot: held back from the account managers until collections runs cleanly (Maya, COO)" in text
    assert "renewals in the next 90 days" in text
    metrics = {m.label: m.value for m in at.metric}
    assert metrics["Churned renewals caught red"] == "28 of 35"
    assert metrics["Green renewals that churned"] == "0 of 166"
    assert metrics["Red flags that renewed anyway"] == "41 of 69"
    assert metrics["Reds that fell 10+ points: churned"] == "15 of 15"
    assert "on these same 69 reds" in text and "26 of them have no usage" in text and "7 of 22 ambers" in text   # review I, M7
    tbl = at.dataframe[0].value
    assert {"Seats in use", "Band", "Overdue invoices", "Disputes", "Open tickets", "Suggested step",
            "Fell 10+ points", "Renews"} <= set(tbl.columns)
    assert tbl.Band.iloc[0].endswith("Red") and tbl.Renews.str.match(r"^\d{1,2} [A-Z][a-z]{2} 20\d\d$").all()
    assert not tbl["Overdue invoices"].str.contains(r"\b1 invoices\b").any()
    # read-only: the screen itself adds no button (the sidebar and footer are the rest of the app)
    main_buttons = [b for b in at.main.button]
    assert not main_buttons, [b.label for b in main_buttons]
    assert not len(q.actions())


def test_app_hides_renewals_from_marcus_and_ravi(scratch):
    from streamlit.testing.v1 import AppTest  # noqa: PLC0415
    for who in ("Marcus Bell", "Ravi Quill"):
        at = AppTest.from_file(str(TOOL / "app.py"), default_timeout=300)
        at.query_params["user"] = who
        at.query_params["screen"] = "renewals"
        at.run()
        assert not at.exception
        assert "Renewals (pilot)" not in at.sidebar.radio[0].options
        assert "Pilot: held back" not in " ".join(m.value for m in at.markdown)
