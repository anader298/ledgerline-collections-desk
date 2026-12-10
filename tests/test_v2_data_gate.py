"""v2 (10 Dec 2026), reviewer feedback: "data-room ticket text was sent to Claude before the Legal sign-off gate".
The saved labels were made during the build, by the coding session, on the case's fictional tickets. These tests pin
that, in the tool itself, no ticket text can reach a provider while config ai_legal_cleared is false, whatever else
is set."""
import sys
from pathlib import Path

import pandas as pd
import pytest

TOOL = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(TOOL / "collections"))
import ai_reader  # noqa: E402
import llm  # noqa: E402
import ticket_signals as ts  # noqa: E402


def test_config_ships_with_legal_not_cleared():
    assert llm.legal_cleared() is False


def test_live_reader_refuses_without_legal_even_with_key_and_dpa_flag(monkeypatch):
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-test-not-real")
    monkeypatch.setenv("LLM_PROVIDER_DPA_CONFIRMED", "1")
    for passed in (False, True):                       # what the caller claims does not matter
        with pytest.raises(RuntimeError, match="ai_legal_cleared"):
            ts.ClaudeReader(legal_cleared=passed)


def test_no_live_path_while_legal_not_cleared(monkeypatch):
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-test-not-real")
    monkeypatch.setenv("LLM_PROVIDER_DPA_CONFIRMED", "1")
    cfg = {"ai_legal_cleared": False}
    assert ai_reader.live_allowed(cfg, allow_live=True) is False
    assert llm.status()[0] is False
    for mode in ("rules", "auto", "cached", "live", None):
        assert ts.pick_reader(mode) is None            # only the offline evaluation reads the saved labels


def test_labels_never_call_the_provider_while_legal_not_cleared(monkeypatch):
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-test-not-real")
    called = []
    monkeypatch.setattr(ai_reader, "_live_labels", lambda t: called.append(len(t)) or pd.DataFrame())
    tickets = pd.DataFrame({"ticket_id": ["T-NOT-IN-CACHE"], "customer_id": ["C0"], "subject": ["s"], "body": ["b"]})
    ai_reader.labels(tickets, {"ai_legal_cleared": False}, allow_live=True)
    assert called == []
