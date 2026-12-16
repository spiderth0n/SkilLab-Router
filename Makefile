PY ?= python3
VENV ?= .venv
BIN := $(VENV)/bin
ifeq ($(OS),Windows_NT)
  BIN := $(VENV)/Scripts
endif

.PHONY: install test lint run demo mcp harness snapshot secrets docker clean

install:
	$(PY) -m venv $(VENV)
	$(BIN)/python -m pip install -U pip
	$(BIN)/python -m pip install -e ".[dev,langgraph]"

lint:
	$(BIN)/python -m ruff check src tests tools

test: lint
	$(BIN)/python tools/secret_scan.py
	$(BIN)/python -m pytest -q

integration:
	$(BIN)/python -m pytest -q -m integration tests/integration

run:
	$(BIN)/skillab-router serve

demo:
	$(BIN)/skillab-router demo

mcp:
	$(BIN)/skillab-router-mcp

harness:
	$(BIN)/skillab-router harness examples/scenarios/*.yaml

snapshot:
	$(BIN)/python tools/build_snapshot.py ../SkilLab-SKILLS

secrets:
	$(BIN)/python tools/secret_scan.py

docker:
	docker compose up -d --build

clean:
	rm -rf $(VENV) .pytest_cache .ruff_cache src/*.egg-info _site
