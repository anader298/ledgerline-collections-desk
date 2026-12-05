"""E2 (final review): the sidebar "Sending on" and "Supervised mode" switches are keyed and idempotent.

Before the fix the toggles had no key, so 3 quick clicks wrote 15 on/off log rows and left sending off. Now each
toggle has a stable key and its on_change handler writes one log row only when the stored setting actually changes.
Uses a scratch action log and state folder; never touches tool/state or tool/outbox.
"""
import sys
from pathlib import Path

import pytest

TOOL = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(TOOL / "collections"))
import engine  # noqa: E402
import plans  # noqa: E402
import queue_data as q  # noqa: E402


@pytest.fixture
def scratch(tmp_path, monkeypatch):
    monkeypatch.setattr(q, "STATE", tmp_path)
    monkeypatch.setattr(q, "ACTIONS_DB", tmp_path / "actions.db")
    monkeypatch.setattr(q, "OUTBOX", tmp_path / "outbox")
    monkeypatch.setattr(engine, "ACTIONS_DB", tmp_path / "actions.db")
    monkeypatch.setattr(engine, "load_plans", lambda *a, **k: plans.empty())
    return tmp_path


def _rows(key):
    a = q.actions()
    return a[a.item_key == f"setting:{key}"] if len(a) else a


def test_switch_clicks_write_one_row_per_real_change(scratch):
    from streamlit.testing.v1 import AppTest  # noqa: PLC0415
    at = AppTest.from_file(str(TOOL / "app.py"), default_timeout=300)
    at.query_params["user"] = "Dana Ruiz"
    at.run()
    assert not at.exception
    send = at.sidebar.toggle(key="tg_sending_on")
    sup = at.sidebar.toggle(key="tg_supervised")
    assert send.label == "Sending on" and send.value and sup.label == "Supervised mode"

    at = at.sidebar.toggle(key="tg_sending_on").set_value(False).run()          # off: one row
    assert not at.exception and q.setting("sending_paused") and len(_rows("sending_paused")) == 1
    assert at.sidebar.toggle(key="tg_sending_on").value is False                # widget matches the store

    at = at.sidebar.toggle(key="tg_sending_on").set_value(True).run()           # back on: second row
    assert not q.setting("sending_paused") and len(_rows("sending_paused")) == 2

    # someone else turns sending off; this tab's stale "on" switch is clicked off: nothing new is written
    q.set_setting("sending_paused", True, "Ravi Quill", q.AS_OF_DEFAULT)
    at = at.sidebar.toggle(key="tg_sending_on").set_value(False).run()
    assert not at.exception and q.setting("sending_paused") and len(_rows("sending_paused")) == 3
    assert at.sidebar.toggle(key="tg_sending_on").value is False

    was = q.setting("supervised")
    at = at.sidebar.toggle(key="tg_supervised").set_value(not was).run()        # Dana flips supervised: one row
    assert not at.exception and q.setting("supervised") == (not was) and len(_rows("supervised")) == 1
    at.run()                                                                    # a plain rerun writes nothing
    assert len(_rows("supervised")) == 1 and len(_rows("sending_paused")) == 3
