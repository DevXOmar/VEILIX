UV_CACHE_DIR ?= .uv-cache
export UV_CACHE_DIR

.PHONY: setup lint test api

setup:
	uv sync --locked

lint:
	uv run --locked ruff check src tests
	uv run --locked ruff format --check src tests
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
