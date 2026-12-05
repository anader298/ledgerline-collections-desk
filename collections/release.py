"""The send release (config release_hour, 17:00). Run it once a day after the bank and Stripe receipts land:

    python collections/release.py                 # today
    python collections/release.py --as-of 2026-10-30

The 08:00 run builds the queue; clicks (and auto mode) only queue sends. This re-checks every send queued for the day
against the day's receipts (engine.release_check), drops the ones that were paid ("paid before send") or held
during the day, and writes the rest to the outbox. It never sends email: messages are .eml files in outbox/.
"""
from __future__ import annotations

import argparse
import datetime as dt
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import queue_data as q  # noqa: E402


def main(argv=None) -> dict:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--as-of", default=str(dt.date.today()))
    a = ap.parse_args(argv)
    q.daily_expiry_check()   # labelled examples: 365 days or ticket gone (review I, M8)
    r = q.release(dt.date.fromisoformat(a.as_of))
    print(f"{a.as_of} {q.release_label()} release: {r['released']} sent, {r['dropped']} dropped, "
          f"{r['waiting']} waiting (sending paused)" if r["waiting"] else
          f"{a.as_of} {q.release_label()} release: {r['released']} sent, {r['dropped']} dropped")
    return r


if __name__ == "__main__":
    main()
