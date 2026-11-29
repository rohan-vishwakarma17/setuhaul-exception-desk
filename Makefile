PY ?= python3
VENV := .venv/bin/python

.PHONY: setup rebuild audit traces m1 pg db import fixture serve web test race report m2 conversations smoke m3 scenarios clean

## One-time: Python 3.12 venv with pinned dependencies, local Postgres cluster
setup:
	/opt/homebrew/bin/python3.12 -m venv .venv && $(VENV) -m pip install -q -r requirements.lock
	scripts/pg_local.sh start

## Milestone 1 ---------------------------------------------------------------
rebuild:
	$(PY) scripts/rebuild_sqlite.py

audit: rebuild
	$(PY) audit/run_audit.py

traces: rebuild
	$(PY) scripts/trace_message.py MSG001 --earliest 12:00 > /dev/null
	$(PY) scripts/trace_message.py MSG016 > /dev/null
	@echo "traces -> evidence/audit/trace_MSG001.md, trace_MSG016.md"

m1: audit traces

## Milestone 2 ---------------------------------------------------------------
pg:
	scripts/pg_local.sh start

## drop + create + migrate + import + default fixture (dev database "setuhaul")
db: pg rebuild
	$(VENV) scripts/db_admin.py reset

import: pg rebuild
	$(VENV) scripts/db_admin.py migrate && $(VENV) scripts/import_pg.py

fixture:
	$(VENV) -m app.fixture --fixture $(or $(F),morning)

## Build the React app (served by the API from web/dist)
web:
	cd web && npm ci --no-audit --no-fund && npm run build

## One process: API + built UI on http://127.0.0.1:8000 (demo reset enabled locally)
serve: pg
	SETUHAUL_ENABLE_DEMO_RESET=1 $(VENV) -m uvicorn app.api:app --host 127.0.0.1 --port 8000

## Full suite against the separate test database (setuhaul_test) and a real 4-worker server
test: pg
	$(VENV) -m pytest -q | tee evidence/test_results.txt

## Integrity proof: ten-client race x5 + concurrency drills, then render the report
race: pg
	$(VENV) -m pytest -q tests/test_concurrency.py tests/test_import_scheduler.py | tee evidence/integrity/pytest_output.txt
	$(VENV) scripts/integrity_report.py

report:
	$(VENV) scripts/integrity_report.py

m2: m1 test report

## Milestone 3 ---------------------------------------------------------------
## Labelled REPLAY transcripts (scripted model, real tools) on the test database
conversations: pg
	$(VENV) scripts/run_conversations.py

## Live model smoke test (OpenRouter :free, or Gemini); PENDING (exit 2) until a key is in .env
smoke: pg
	-$(VENV) scripts/live_smoke.py

m3: web test conversations smoke

## Milestone 4: the 14 mandated replayable scenarios -> evidence/scenarios/*.json + index.md
scenarios: pg
	$(VENV) -m pytest -q tests/test_scenarios.py
	$(VENV) scripts/scenario_index.py

clean:
	rm -rf data/build
