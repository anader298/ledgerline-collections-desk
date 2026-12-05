"""Optional AI provider wrapper. The tool runs complete without it.

Enabled only when ALL of these hold:
  - config ai_legal_cleared is true (Legal's written sign-off; the same gate as the AI ticket reader)
  - ANTHROPIC_API_KEY is set
  - LLM_PROVIDER_DPA_CONFIRMED=1 (policy: customer financial data and ticket
    text may only go to a provider with a DPA that does not train on the data)
  - the `anthropic` package is installed (optional; not in requirements.txt)
Model: LEDGERLINE_MODEL, default "claude-sonnet-5-5".

Every call, refusal and failure is logged to tool/build/out/llm_calls.jsonl
with purpose and record ids only, never prompt or response bodies.

What is sent: the contact's first name, years as a customer, count of paid
invoices, share paid late, and the reminder stage. No amounts, no invoice
ids, no ticket text.
"""
from __future__ import annotations

import datetime as dt
import json
import os
from pathlib import Path

LOG = Path(__file__).resolve().parents[1] / "build" / "out" / "llm_calls.jsonl"
DEFAULT_MODEL = "claude-sonnet-5-5"

SYSTEM = (
    "You write one sentence for a payment reminder email from a small software "
    "company's finance team to a long-standing customer. The sentence goes right "
    "after the greeting. It acknowledges the relationship in a warm, plain way. "
    "Rules: one sentence, under 30 words. No amounts, dates, invoice numbers, "
    "deadlines or day counts. No mention of consequences of any kind. No dashes "
    "of any kind. Do not use the words late, overdue, final or urgent. "
    "Return only the sentence."
)


def model() -> str:
    return os.environ.get("LEDGERLINE_MODEL", DEFAULT_MODEL)


def legal_cleared() -> bool:
    """The same Legal gate as the AI ticket reader (review I, B1): config ai_legal_cleared must be a literal true."""
    try:
        import yaml  # noqa: PLC0415
        cfg = yaml.safe_load((Path(__file__).resolve().parent / "config.yaml").read_text()) or {}
    except Exception:
        return False
    return cfg.get("ai_legal_cleared") is True


def status() -> tuple[bool, str]:
    if not legal_cleared():
        return False, "config ai_legal_cleared is not true (waits for Legal's written sign-off)"
    try:
        import queue_data  # noqa: PLC0415
        if queue_data.ai_mode() == "off":
            return False, "Dana's AI switch is off"
    except Exception:
        return False, "Dana's AI switch could not be read"
    if not os.environ.get("ANTHROPIC_API_KEY"):
        return False, "no ANTHROPIC_API_KEY"
    if os.environ.get("LLM_PROVIDER_DPA_CONFIRMED") != "1":
        return False, "LLM_PROVIDER_DPA_CONFIRMED is not 1"
    try:
        import anthropic  # noqa: F401
    except ImportError:
        return False, "anthropic package not installed"
    return True, "enabled"


def enabled() -> bool:
    return status()[0]


def _log(purpose: str, record_ids, outcome: str, **extra) -> None:
    LOG.parent.mkdir(parents=True, exist_ok=True)
    row = {"ts": dt.datetime.now().isoformat(timespec="seconds"), "purpose": purpose,
           "record_ids": list(record_ids), "model": model(), "outcome": outcome, **extra}
    with LOG.open("a") as f:
        f.write(json.dumps(row) + "\n")


def personal_sentence(facts: dict, record_ids) -> str | None:
    """One sentence acknowledging context, or None (AI off, refused, failed)."""
    ok, why = status()
    if not ok:
        return None
    import anthropic

    user = (
        f"Contact first name: {facts.get('first_name')}\n"
        f"Years as a customer: {facts.get('tenure_years')}\n"
        f"Invoices paid so far: {facts.get('n_paid')}\n"
        f"Percent of invoices paid after the due date: {facts.get('pct_late')}\n"
        f"Reminder stage: {facts.get('stage')}"
    )
    try:
        client = anthropic.Anthropic()
        resp = client.beta.messages.create(
            model=model(),
            max_tokens=1024,
            output_config={"effort": "low"},
            system=SYSTEM,
            messages=[{"role": "user", "content": user}],
            betas=["server-side-fallback-2026-07-01"],
            fallbacks="default",
        )
    except Exception as e:  # any provider error: fall back to the template
        _log("personal_sentence", record_ids, "error", error=type(e).__name__)
        return None
    if resp.stop_reason == "refusal":
        _log("personal_sentence", record_ids, "refusal")
        return None
    text = "".join(b.text for b in resp.content if getattr(b, "type", "") == "text").strip()
    _log("personal_sentence", record_ids, "ok",
         input_tokens=getattr(resp.usage, "input_tokens", None),
         output_tokens=getattr(resp.usage, "output_tokens", None))
    return text or None
