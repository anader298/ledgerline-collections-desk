"""Demo readiness: the View radio keeps its identity across screen changes (the dropped-click defect), and the cached
morning load is keyed on everything it reads, so a mark, approval or send shows on the next run.
State goes to pytest's tmp folders; nothing is sent.
"""
import sqlite3
import sys
import time
from pathlib import Path

import pytest

TOOL = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(TOOL / "collections"))
import engine  # noqa: E402
import plans  # noqa: E402
import queue_data as q  # noqa: E402
import yaml_cache  # noqa: E402

AS_OF = "2026-10-31"


@pytest.fixture
def scratch(tmp_path, monkeypatch):
    monkeypatch.setattr(q, "STATE", tmp_path)
    monkeypatch.setattr(q, "ACTIONS_DB", tmp_path / "actions.db")
    monkeypatch.setattr(q, "OUTBOX", tmp_path / "outbox")
    monkeypatch.setattr(engine, "ACTIONS_DB", tmp_path / "actions.db")
    monkeypatch.setattr(engine, "load_plans", lambda *a, **k: plans.empty())
    return tmp_path


# ---------------------------------------------------------------- the View radio defect
def test_view_radio_keeps_its_id_so_back_to_back_switches_both_land(scratch):
    """Root cause: the radio had no key and took index= from ?screen=, so its id changed one run after every switch
    and the next click on the stale widget was dropped. Keyed on "screen", the id is stable and every click lands."""
    from streamlit.testing.v1 import AppTest  # noqa: PLC0415
    at = AppTest.from_file(str(TOOL / "app.py"), default_timeout=300)
    at.query_params["user"] = "Dana Ruiz"
    at.query_params["screen"] = "held"
    at.run()
    assert not at.exception
    at.sidebar.toggle(key="show_extras").set_value(True).run()        # v2: Renewals sits behind "Show extras"
    radio = at.sidebar.radio(key="screen")
    first_id = radio.id
    for target in ("disputes", "sent", "held", "renewals"):
        at.sidebar.radio(key="screen").set_value(target).run()
        assert not at.exception, target
        assert at.sidebar.radio(key="screen").value == target
        assert at.sidebar.radio(key="screen").id == first_id          # same widget every run
        assert at.query_params["screen"] == target                     # the link follows the screen
    at.run()                                                           # a plain rerun keeps the screen
    assert at.sidebar.radio(key="screen").value == "renewals" and at.sidebar.radio(key="screen").id == first_id


def test_screen_query_param_seeds_only_the_first_run(scratch):
    from streamlit.testing.v1 import AppTest  # noqa: PLC0415
    at = AppTest.from_file(str(TOOL / "app.py"), default_timeout=300)
    at.query_params["user"] = "Dana Ruiz"
    at.query_params["screen"] = "sent"
    at.run()
    assert at.sidebar.radio(key="screen").value == "sent"
    at.sidebar.radio(key="screen").set_value("disputes").run()
    assert at.sidebar.radio(key="screen").value == "disputes"


# ---------------------------------------------------------------- cache invalidation
def test_load_key_changes_when_today_is_logged_and_not_for_an_earlier_morning(scratch):
    k31, k30 = q.load_key(AS_OF), q.load_key("2026-10-30")
    q.log_action(AS_OF, "INV-1", "queued_for_release", "Marcus Bell")
    assert q.load_key(AS_OF) != k31                       # today's bundle reloads
    assert q.load_key("2026-10-30") == k30                # yesterday's cached bundle stays valid
    assert q.load_key(AS_OF) == q.load_key(AS_OF)         # stable while nothing changes


def test_load_key_changes_when_a_row_is_removed(scratch):
    q.log_action(AS_OF, "INV-1", "queued_for_release", "Marcus Bell")
    k = q.load_key(AS_OF)
    with sqlite3.connect(scratch / "actions.db") as c:
        c.execute("DELETE FROM action_log")
    assert q.load_key(AS_OF) != k


def test_load_key_follows_the_send_switch(scratch):
    k = q.load_key(AS_OF)
    time.sleep(0.01)
    q.set_setting("sending_paused", True, "Marcus Bell", AS_OF)
    assert q.load_key(AS_OF) != k


def test_yaml_cache_rereads_an_edited_file_and_hands_out_copies(tmp_path):
    p = tmp_path / "c.yaml"
    p.write_text("a: 1\n")
    got = yaml_cache.load(p)
    got["a"] = 99
    assert yaml_cache.load(p) == {"a": 1}                 # a caller's change never reaches the cache
    p.write_text("a: 22\n")
    assert yaml_cache.load(p) == {"a": 22}                # the size changed, so it is re-read
