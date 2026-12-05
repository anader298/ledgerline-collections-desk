"""AI reader on lead form text: SHADOW ONLY (decision 1). It may record a label; it never changes a lane.

Form text is personal data; Legal has not answered (config mode.ai_legal_cleared = false). Until then:
  * no live model call is made from this module, ever (there is no call path here at all);
  * labels come only from a build-time cache, tool/data/llm_cache/lead_labels.jsonl, one JSON object per line:
      {"lead_id": "...", "label": "student|vendor|competitor|spam|existing_customer|buyer|unclear",
       "confidence": 0.0-1.0, "quote": "verbatim words from the message", "labeled_on": "YYYY-MM-DD"}
  * if the cache is missing (it is, on 4 Dec 2026), every lead is labelled None with source 'none: rules only'.

attach() copies the lane columns before and asserts they are unchanged after: shadow cannot move a route.
"""
from __future__ import annotations

import json
from pathlib import Path

import pandas as pd

HERE = Path(__file__).resolve().parent
CACHE = HERE.parent / "data" / "llm_cache" / "lead_labels.jsonl"
ROUTE_COLS = ("lane", "reason", "assignee")


def live_allowed(cfg: dict) -> bool:
    """Only Legal's clearance could ever allow a live read. Even then this build has no live path (shadow only)."""
    return bool(cfg["mode"].get("ai_legal_cleared", False))


def load_cache(path: str | Path = CACHE) -> pd.DataFrame:
    p = Path(path)
    cols = ["lead_id", "label", "confidence", "quote", "labeled_on"]
    if not p.exists():
        return pd.DataFrame(columns=cols)
    rows = [json.loads(x) for x in p.read_text().splitlines() if x.strip()]
    return pd.DataFrame(rows, columns=cols)


def attach(lanes: pd.DataFrame, labels: pd.DataFrame | None = None) -> pd.DataFrame:
    """Add shadow_label / shadow_confidence / shadow_quote / shadow_source. Lane, reason and assignee are untouched."""
    labels = load_cache() if labels is None else labels
    before = lanes[list(ROUTE_COLS)].copy()
    lab = labels.rename(columns={"label": "shadow_label", "confidence": "shadow_confidence", "quote": "shadow_quote"})
    lab = lab[["lead_id", "shadow_label", "shadow_confidence", "shadow_quote"]].drop_duplicates("lead_id")
    out = lanes.merge(lab, on="lead_id", how="left")
    out["shadow_source"] = out.shadow_label.notna().map({True: "cache", False: "none: rules only"})
    # The guarantee, checked every call: shadow never changes a route.
    pd.testing.assert_frame_equal(out[list(ROUTE_COLS)].reset_index(drop=True), before.reset_index(drop=True))
    return out
