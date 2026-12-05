.PHONY: install dev test test-integration lint format typecheck migrate migration check sweep-storage

install:            ## Install dependencies
	uv sync

dev:                ## Run the API with auto-reload on :8000
	uv run uvicorn --factory free_pooja.main:create_app --reload --port 8000

test:               ## Unit + API tests (no database needed)
	uv run pytest

test-integration:   ## Against a disposable Postgres: TEST_DATABASE_URL=... make test-integration
	uv run pytest tests/integration

lint:
	uv run ruff check src tests migrations
	uv run ruff format --check src tests migrations

format:
	uv run ruff check --fix src tests migrations
	uv run ruff format src tests migrations

typecheck:
	uv run mypy src tests

migrate:            ## Apply migrations to DATABASE_URL
	uv run alembic upgrade head

migration:          ## New migration from model changes: make migration m="add phone column"
	uv run alembic revision --autogenerate -m "$(m)"

sweep-storage:      ## Delete replaced / unpublished clips queued in storage_cleanup (run on a schedule)
	uv run python -m free_pooja.cleanup

check: lint typecheck test
