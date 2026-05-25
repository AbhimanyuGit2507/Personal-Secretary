SHELL := /bin/bash
PYTHON ?= python3
BACKEND_DIR := backend
EXTENSION_DIR := extensions/chrome-behavior-tracker

.PHONY: install lint typecheck test test-extension migrate run-api run-worker worker-once dispatch-once smoke smoke-extension smoke-extension-browser up up-app down

install:
	cd $(BACKEND_DIR) && $(PYTHON) -m pip install -e '.[dev]'

lint:
	cd $(BACKEND_DIR) && $(PYTHON) -m ruff check .

typecheck:
	cd $(BACKEND_DIR) && $(PYTHON) -m mypy app

test:
	cd $(BACKEND_DIR) && $(PYTHON) -m pytest

test-extension:
	cd $(EXTENSION_DIR) && npm test

migrate:
	cd $(BACKEND_DIR) && $(PYTHON) -m alembic upgrade head

run-api:
	cd $(BACKEND_DIR) && $(PYTHON) -m uvicorn app.main:app --reload --host 0.0.0.0 --port $${API_PORT:-8000}

run-worker:
	cd $(BACKEND_DIR) && $(PYTHON) -m app.workers.cli serve

worker-once:
	cd $(BACKEND_DIR) && $(PYTHON) -m app.workers.cli worker-once

dispatch-once:
	cd $(BACKEND_DIR) && $(PYTHON) -m app.workers.cli dispatch-once

smoke:
	./scripts/backend-smoke.sh

smoke-extension:
	node ./scripts/extension-smoke-check.mjs

smoke-extension-browser:
	cd $(EXTENSION_DIR) && npm run smoke:browser

up:
	docker compose up -d postgres redis

up-app:
	docker compose up -d --build postgres redis api worker

down:
	docker compose down
