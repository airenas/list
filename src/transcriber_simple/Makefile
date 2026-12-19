cfg ?= .env
-include $(cfg)
####################################################################
.PHONY: help install sync run/api run/worker test lint format clean

VENV := .venv
VENV_PYTHON := $(VENV)/bin/python
UV := $(shell which uv)
SERVER_PORT ?= 8000
SERVER_HOST ?= 0.0.0.0
####################################################################
help:
	@echo "Transcriber Simple - Makefile Targets"
	@echo ""
	@echo "Setup:"
	@echo "  make install     - Install dependencies with uv"
	@echo ""
	@echo "Development:"
	@echo "  make run/api     - Run API server (default: 0.0.0.0:8000)"
	@echo "  make run/worker  - Run background worker"
	@echo "  make test        - Run pytest tests"
	@echo ""
	@echo "Code Quality:"
	@echo "  make lint        - Run ruff linter"
	@echo "  make format      - Format code with black"
	@echo "  make format/check - Check formatting without changes"
	@echo "  make type-check  - Run mypy type checker"
	@echo ""
	@echo "Maintenance:"
	@echo "  make clean       - Remove cache and build artifacts"
	@echo ""
	@echo "Configuration:"
	@echo "  SERVER_PORT (default: 8000)   - API server port"
	@echo "  HOST (default: 0.0.0.0) - API server host"
	@echo ""
	@echo "Examples:"
	@echo "  make run/api             # Run on 0.0.0.0:8000"
	@echo "  make run/api SERVER_PORT=9000   # Run on 0.0.0.0:9000"
	@echo "  make run/api SERVER_HOST=127.0.0.1 SERVER_PORT=3000  # Localhost on port 3000"
	@echo ""
####################################################################
check/uv:
	@if [ -z "$(UV)" ]; then \
		echo "Error: uv not found. Install from https://astral.sh/uv/"; \
		exit 1; \
	fi
####################################################################
check/venv: check/uv
	@if [ ! -d "$(VENV)" ]; then \
		echo "Virtual environment not found. Creating..."; \
		$(UV) venv $(VENV); \
	fi
####################################################################
install: check/uv
	@echo "Creating virtual environment with uv..."
	$(UV) venv $(VENV)
	@echo "Installing dependencies..."
	$(UV) sync --all-extras --all-packages
	@echo "✓ Setup complete!"
	cd packages/worker_dia && make install
####################################################################
run/api: check/venv
	@echo "Starting API server on $(SERVER_HOST):$(SERVER_PORT)..."
	. $(VENV)/bin/activate && $(VENV_PYTHON) -m uvicorn gateway.app:app --host $(SERVER_HOST) --port $(SERVER_PORT) --reload
####################################################################
run/worker: check/venv
	@echo "Starting background workers (Transcriber + Cleaner)..."
	. $(VENV)/bin/activate && $(VENV_PYTHON) -m worker.app
####################################################################
run/worker-dia: check/venv
	@echo "Starting background workers (Diarization)..."
	cd packages/worker_dia && make run/worker
####################################################################
test_packages=packages/common/tests packages/gateway/tests packages/worker/tests
code_packages=packages/common/src packages/gateway/src packages/worker/src

test: check/venv
	. $(VENV)/bin/activate && $(VENV_PYTHON) -m pytest $(test_packages) -v --tb=short
	cd packages/worker_dia && make test
.PHONY: test
####################################################################
test/cov: check/venv
	. $(VENV)/bin/activate && $(VENV_PYTHON) -m pytest $(test_packages) -v --cov=src --cov-report=html
	@echo "Coverage report generated in htmlcov/index.html"
.PHONY: test/cov
####################################################################
lint: check/venv
	. $(VENV)/bin/activate && $(VENV_PYTHON) -m ruff check $(code_packages) $(test_packages)
	cd packages/worker_dia && make lint
.PHONY: lint
####################################################################
lint/fix: check/venv
	. $(VENV)/bin/activate && $(VENV_PYTHON) -m ruff check --fix $(code_packages) $(test_packages) 
	cd packages/worker_dia && make lint/fix
.PHONY: lint/fix
####################################################################
format: check/venv
	. $(VENV)/bin/activate && $(VENV_PYTHON) -m black $(code_packages) $(test_packages)
	cd packages/worker_dia && make format
.PHONY: format
####################################################################
format/check: check/venv
	. $(VENV)/bin/activate && $(VENV_PYTHON) -m black --check $(code_packages) $(test_packages)
	cd packages/worker_dia && make format/check
.PHONY: format/check
####################################################################
type-check: check/venv
	. $(VENV)/bin/activate && $(VENV_PYTHON) -m mypy $(code_packages)
	cd packages/worker_dia && make type-check
.PHONY: type-check
####################################################################
clean:
	find . -type d -name __pycache__ -exec rm -rf {} + 2>/dev/null || true
	find . -type d -name .pytest_cache -exec rm -rf {} + 2>/dev/null || true
	find . -type d -name .mypy_cache -exec rm -rf {} + 2>/dev/null || true
	find . -type d -name *.egg-info -exec rm -rf {} + 2>/dev/null || true
	rm -rf .coverage htmlcov build dist 2>/dev/null || true
	rm -rf $(VENV)
	@echo "✓ Cleaned build artifacts"
	cd packages/worker_dia && make clean
.PHONY: clean
####################################################################
.EXPORT_ALL_VARIABLES:
