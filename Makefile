.PHONY: install dev-install lint test eval run-server run-web run-digest tf-validate

install:
	python3 -m pip install -e .

dev-install:
	python3 -m pip install -e ".[dev]"

lint:
	ruff check stock_pulse tests evals

test:
	MARKET_DATA_MODE=mock pytest

eval:
	MARKET_DATA_MODE=mock python3 evals/run_evals.py

run-server:
	uvicorn stock_pulse.server:app --host 0.0.0.0 --port 8080 --reload

run-web:
	adk web .

run-digest:
	MARKET_DATA_MODE=mock python3 -m stock_pulse.server --run-digest pre_market

tf-validate:
	cd infra/terraform && terraform init -backend=false && terraform validate
