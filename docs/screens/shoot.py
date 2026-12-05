"""Screenshot every screen of the running app into this folder.

    make -C tool run            # in one terminal (port 8501), or PORT=... sh tool/run.sh
    .venv/bin/python tool/docs/screens/shoot.py [--url http://localhost:8501] [--as-of 2026-10-31]

Also prints any Streamlit exception text found on a page and exits 1 if there is one.
"""
import argparse
import sys
from pathlib import Path

from playwright.sync_api import sync_playwright

HERE = Path(__file__).resolve().parent
SCREENS = ["marcus", "dana", "am", "sent", "held"]

ap = argparse.ArgumentParser()
ap.add_argument("--url", default="http://localhost:8501")
ap.add_argument("--as-of", default="2026-10-31")
ap.add_argument("--only", nargs="*", default=SCREENS)
a = ap.parse_args()

bad = 0
with sync_playwright() as p:
    br = p.chromium.launch()
    pg = br.new_page(viewport={"width": 1440, "height": 1000}, device_scale_factor=1)
    for s in a.only:
        pg.goto(f"{a.url}/?screen={s}&as_of={a.as_of}" + ("&user=Dana%20Ruiz" if s == "dana" else ""))
        pg.wait_for_selector("div.footer, [data-testid='stException']", timeout=90000)
        pg.wait_for_timeout(1500)
        errs = pg.locator("[data-testid='stException']")
        if errs.count():
            bad += 1
            print(f"[{s}] EXCEPTION:", errs.first.inner_text()[:2000])
        out = HERE / f"{s}.png"
        h = pg.evaluate("""() => { const m = document.querySelector('[data-testid="stMain"]') || document.body;
                                   return Math.max(m.scrollHeight, document.body.scrollHeight); }""")
        pg.set_viewport_size({"width": 1440, "height": min(int(h) + 40, 6000)})
        pg.wait_for_timeout(800)
        pg.screenshot(path=str(out), full_page=True)
        pg.set_viewport_size({"width": 1440, "height": 1000})
        print("saved", out)
    br.close()
sys.exit(1 if bad else 0)
