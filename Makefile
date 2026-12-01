VENV := .venv
BIN := $(VENV)/bin
SAMPLE_REPORT := evals/reports/sample-pass.json
RUN_ID ?= $(shell date -u +%Y%m%dT%H%M%SZ)
# Directory of the run that `make report` turns into HTML; default: the newest one.
RESULTS ?= $(shell ls -dt evals/results/*/ 2>/dev/null | head -1)

.PHONY: install test lint evals-smoke evals-full gate-sample report

install:
	python3 -m venv $(VENV)
	$(BIN)/pip install -e ".[dev]"

test:
	$(BIN)/pytest

lint:
	$(BIN)/ruff check .
	$(BIN)/ruff format --check .
	$(BIN)/mypy --strict triage evals tests
	$(BIN)/python -m compileall -q -x fixtures triage evals tests

# Live evals call the real model. Behind a corporate proxy set the CA bundle for the command:
#   SSL_CERT_FILE=/path/to/corporate-ca.pem make evals-smoke
# The gate result decides the exit code.
evals-smoke:
	$(BIN)/python -m evals.run_evals --dataset smoke --out evals/results/smoke-$(RUN_ID)
	$(BIN)/python -m evals.gate evals/results/smoke-$(RUN_ID)/report.json

evals-full:
	$(BIN)/python -m evals.run_evals --dataset full --out evals/results/full-$(RUN_ID)
	$(BIN)/python -m evals.gate evals/results/full-$(RUN_ID)/report.json

# Offline (CI): the gate on a committed synthetic report that must pass.
gate-sample:
	$(BIN)/python -m evals.gate $(SAMPLE_REPORT)

# Optional: needs the Allure CLI. Writes allure-results/ from $(RESULTS), then builds HTML.
report:
	@command -v allure >/dev/null || { echo "allure CLI not found: install it (e.g. 'brew install allure') to build the HTML report"; exit 1; }
	@test -n "$(RESULTS)" || { echo "no results: run 'make evals-smoke' first or pass RESULTS=<dir>"; exit 1; }
	rm -rf allure-results
	$(BIN)/python -m evals.allure_export $(RESULTS)
	allure generate allure-results -o allure-report --clean
