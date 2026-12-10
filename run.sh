#!/bin/sh
# Collections Desk: one command from a fresh clone to the running queue UI.
#   sh run.sh        (or: make run)
# First run: creates .venv, installs requirements.txt, builds build/collections.duckdb from the data room.
# Env: DATA_ROOM   folder holding the Ledgerline data room (README.md, finance/, support/, customers/)
#                  default ../ledgerline-data-room (a folder next to the repo)
#      PORT        8501
#      PYTHON      a Python 3.12+ to use instead of .venv
#      SKIP_EVAL_BUILD=1  do not build build/out/eval_*.parquet in the background when missing
#      COLLECTIONS_AI=off (default): no API key is passed on. It never changes a decision: AI reaches a decision only
#                  through the AI ticket reader switch (config ai_legal_cleared, then Dana's choice in the app).
set -e
COLLECTIONS_AI="${COLLECTIONS_AI:-off}"; export COLLECTIONS_AI
if [ "$COLLECTIONS_AI" = "off" ]; then unset ANTHROPIC_API_KEY LLM_PROVIDER_DPA_CONFIRMED; fi
cd "$(dirname "$0")"
if [ -z "$DATA_ROOM" ] && [ -d demo-data/ledgerline-data-room ]; then DATA_ROOM=demo-data/ledgerline-data-room; fi   # v2: bundled
DATA_ROOM="${DATA_ROOM:-../ledgerline-data-room}"; export DATA_ROOM
if [ -z "$PYTHON" ]; then
  if [ -x ../.venv/bin/python ]; then PYTHON=../.venv/bin/python      # the case folder's own environment
  else
    if [ ! -x .venv/bin/python ]; then echo "Creating .venv ..."; python3 -m venv .venv; fi
    PYTHON=.venv/bin/python
  fi
fi
if ! "$PYTHON" -c "import streamlit, duckdb, pandas, pyarrow, yaml" 2>/dev/null; then
  echo "Installing requirements.txt (first run only, about a minute) ..."
  "$PYTHON" -m pip install -q --disable-pip-version-check -r requirements.txt
fi
if [ ! -f build/collections.duckdb ]; then
  echo "Building build/collections.duckdb from $DATA_ROOM (about 5 seconds) ..."
  "$PYTHON" -I collections/build.py --data-room "$DATA_ROOM" --as-of 2026-10-31
fi
# Renewals (pilot) tab: the desk table for the app's as-of date and the replay, built once if missing
"$PYTHON" -I renewals/desk_tab.py --as-of 2026-10-31 >/dev/null || echo "Renewals tab data not built; the tab computes it live."
# Lead Desk (SAL-1) tab: the Jan to Oct replay lanes, built once if missing (reads ../dataroom.duckdb, else build/)
"$PYTHON" -I leads/lead_tab.py >/dev/null || echo "Lead Desk replay not built; the tab's replay box says how to build it."
# AI replay screen: build/out/eval_*.parquet come from the evaluation (6 to 14 minutes on a first run); built once,
# in the background, if missing (log: build/eval_build.log); `make eval` builds them in the foreground.
# The evaluation reads the engine, ticket signal, matching and drafting outputs, so those are
# built first, in the foreground (about 10 seconds). Its report goes to build/, never over the committed docs/.
if [ ! -f build/out/eval_ai_verdict.parquet ] && [ -z "$SKIP_EVAL_BUILD" ]; then
  if [ ! -f build/out/ticket_signals.parquet ] || [ ! -f build/out/drafts.parquet ]; then
    echo "Building the engine, ticket signal, matching and drafting outputs the evaluation reads (about 10 seconds) ..."
    "$PYTHON" -I collections/engine.py --as-of 2026-10-31 >/dev/null
    # Claude's saved labels beside the rules (never a live call); the app ignores this file and reads rules live
    "$PYTHON" -I collections/ticket_signals.py --as-of 2026-10-31 --mode eval_cached >/dev/null
    "$PYTHON" -I collections/matching.py --as-of 2026-10-31 >/dev/null
    "$PYTHON" -I collections/drafting.py --as-of 2026-10-31 >/dev/null
  fi
  echo "Building the evaluation files for the AI replay screen in the background, 6 to 14 minutes (log: build/eval_build.log) ..."
  mkdir -p build; nohup "$PYTHON" -I eval/run_eval.py --doc-dir build > build/eval_build.log 2>&1 &
fi
mkdir -p state outbox
"$PYTHON" -I collections/queue_data.py --expiry-check >/dev/null || echo "Labelled-example expiry check failed (see above)."
echo "Collections Desk on http://localhost:${PORT:-8501} (AI $COLLECTIONS_AI). Ctrl+C to stop."
exec "$PYTHON" -m streamlit run app.py --server.port "${PORT:-8501}" --server.address localhost --server.headless true \
  --browser.gatherUsageStats false --theme.base light
