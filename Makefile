# make run      start the queue UI (first run: .venv, requirements, database)
# make test     build every output the tests read (the eval_*.parquet files too, once, if missing), then run the suite
# make eval     build every output the evaluation reads, then write docs/EVALUATION.md (about 3 minutes)
# make data     rebuild the database, the B, C, D outputs and the renewals and leads files in build/out/
# make screens  refresh the screenshots in docs/screens/ (needs playwright and a running app)
# Env: DATA_ROOM (see run.sh), PY (Python to use)
PY ?= $(shell if [ -x ../.venv/bin/python ]; then echo ../.venv/bin/python; elif [ -x .venv/bin/python ]; then echo .venv/bin/python; else echo python3; fi)
DATA_ROOM ?= $(shell if [ -d demo-data/ledgerline-data-room ]; then echo demo-data/ledgerline-data-room; else echo ../ledgerline-data-room; fi)
export DATA_ROOM

.PHONY: run data test eval eval-data screens

run:
	sh run.sh

build/collections.duckdb:
	$(PY) -I collections/build.py --data-room "$(DATA_ROOM)" --as-of 2026-10-31

data: build/collections.duckdb
	$(PY) -I collections/engine.py --as-of 2026-10-31
	$(PY) -I collections/matching.py --as-of 2026-10-31
	$(PY) -I collections/drafting.py --as-of 2026-10-31
	$(PY) -I renewals/brief.py --as-of 2026-10-31
	$(PY) -I renewals/replay.py --no-report
	$(PY) -I leads/replay.py --no-report

# the AI replay screen and its test read build/out/eval_*.parquet; a fresh clone has none (REVIEW_K minor 13)
eval-data: data
	@if [ ! -f build/out/eval_ai_verdict.parquet ]; then $(PY) -I eval/run_eval.py; fi

test: data eval-data
	$(PY) -I -m pytest -q

eval: data
	$(PY) -I eval/run_eval.py

screens:
	$(PY) docs/screens/shoot.py
