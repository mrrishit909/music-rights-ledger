export DATABASE_URL ?= postgresql://app:app-dev-only@127.0.0.1:55223/app
PY = ./venv/bin/python
BASE = http://127.0.0.1:8223

bootstrap:      ## local virtualenv + database container
	python3 -m venv venv && ./venv/bin/pip install -q -r requirements-dev.txt
	docker compose up -d db
seed:           ## migrate and load the synthetic world (no-op if already seeded)
	$(PY) -m mr.seed --if-empty
dev:            ## API with reload on :8223, jobs run by a local worker
	($(PY) -m core.jobs mr.api &) && $(PY) -m uvicorn mr.api:app --reload --port 8223
test:
	$(PY) -m pytest --cov=mr --cov=core --cov-report=term-missing
demo:           ## the full stack in Docker, then the demo scenario against it
	docker compose up --build -d --wait && $(PY) -m core.scenario $(BASE)
load-test:      ## run `make demo` first
	$(PY) -m core.loadtest $(BASE) pub-rights_manager-demo 32 10 "GET /v1/assets/fd6af734-2e56-5e5f-8574-13edb2319111/rights" "GET /v1/statements/bad7a0f0-1c61-5ea3-87b3-b5abf8919776" "GET /v1/assets/fd6af734-2e56-5e5f-8574-13edb2319111/rights" 
reset:          ## drop all data (volume included)
	docker compose down -v
.PHONY: bootstrap seed dev test demo load-test reset
