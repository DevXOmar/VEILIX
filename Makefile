UV_CACHE_DIR ?= .uv-cache
export UV_CACHE_DIR

.PHONY: setup lint test api

setup:
	uv sync --locked

lint:
	uv run --locked ruff check src tests scripts
	uv run --locked ruff format --check src tests scripts
	uv run --locked ty check src tests

test:
	uv run --locked pytest

api:
	uv run --locked uvicorn veilix.api.main:app --no-access-log

.PHONY: demo dashboard
demo:
	uv run --locked python -m veilix.demo

dashboard:
	uv run --locked streamlit run src/veilix/dashboard.py

.PHONY: bankbench bankbench-verify evaluate browser-check
bankbench:
	uv run --locked veilix dataset generate smoke --provenance docs/bankbench/sources.json
	uv run --locked veilix dataset generate standard --provenance docs/bankbench/sources.json
	uv run --locked veilix dataset generate large --provenance docs/bankbench/sources.json
	uv run --locked veilix dataset generate stress --provenance docs/bankbench/sources.json
	uv run --locked python scripts/veilix_privacy_challenge.py generate

bankbench-verify:
	uv run --locked veilix dataset verify smoke --reproducible
	uv run --locked veilix dataset verify standard --reproducible
	uv run --locked veilix dataset verify large --reproducible
	uv run --locked veilix dataset verify stress --reproducible
	uv run --locked python scripts/veilix_privacy_challenge.py verify

evaluate:
	bash scripts/evaluate.sh

browser-check:
	uv run --locked python scripts/browser-smoke.py
