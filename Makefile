# ─────────────────────────────────────────────────────────────────────────────
# Pay Me On Time — Developer Makefile
# ─────────────────────────────────────────────────────────────────────────────
# Usage:
#   make dev          Start FastAPI server for manual testing (hot-reload)
#   make test         Run unit tests
#   make test-cov     Run tests with HTML coverage report
#   make install      Create .venv and install all dependencies
#   make check        Run tests + lint (CI gate)
#   make stripe       Start Stripe webhook listener (requires stripe CLI)
#   make ngrok        Expose localhost:8000 via ngrok (requires ngrok)
#   make send-test    Send a test Gmail Pub/Sub payload to /webhook/gmail
#   make clean        Remove __pycache__, .pyc, coverage artefacts
#   make docs         Open HTML docs in browser
# ─────────────────────────────────────────────────────────────────────────────

PYTHON     := .venv/bin/python
PIP        := .venv/bin/pip
PYTEST     := .venv/bin/python -m pytest
UVICORN    := .venv/bin/uvicorn
PYTHONPATH := src

PORT       ?= 8000
HOST       ?= 127.0.0.1
ENV_FILE   ?= .env

.DEFAULT_GOAL := help

# ── Colours ───────────────────────────────────────────────────────────────────
BOLD  := \033[1m
CYAN  := \033[36m
GREEN := \033[32m
RESET := \033[0m

# ─────────────────────────────────────────────────────────────────────────────
# help
# ─────────────────────────────────────────────────────────────────────────────
.PHONY: help
help:
	@echo ""
	@echo "$(BOLD)Pay Me On Time$(RESET)"
	@echo ""
	@echo "  $(CYAN)make dev$(RESET)          Start FastAPI server with hot-reload"
	@echo "  $(CYAN)make test$(RESET)         Run unit tests"
	@echo "  $(CYAN)make test-cov$(RESET)     Run tests + open HTML coverage report"
	@echo "  $(CYAN)make install$(RESET)      Create .venv + install deps"
	@echo "  $(CYAN)make check$(RESET)        tests + lint (CI gate)"
	@echo "  $(CYAN)make stripe$(RESET)       Forward Stripe webhooks to localhost"
	@echo "  $(CYAN)make ngrok$(RESET)        Expose localhost:$(PORT) via ngrok"
	@echo "  $(CYAN)make send-test$(RESET)    POST a fake Gmail Pub/Sub payload"
	@echo "  $(CYAN)make clean$(RESET)        Remove caches and build artefacts"
	@echo "  $(CYAN)make docs$(RESET)         Open HTML docs in browser"
	@echo ""

# ─────────────────────────────────────────────────────────────────────────────
# install
# ─────────────────────────────────────────────────────────────────────────────
.PHONY: install
install:
	@echo "$(BOLD)→ Creating .venv$(RESET)"
	python3 -m venv .venv
	$(PIP) install --upgrade pip
	$(PIP) install -r requirements.txt
	@echo "$(GREEN)✓ Done. Run 'make dev' to start.$(RESET)"

# ─────────────────────────────────────────────────────────────────────────────
# dev  — main manual-test target
# ─────────────────────────────────────────────────────────────────────────────
.PHONY: dev
dev: _require_venv _require_env
	@echo "$(BOLD)→ Starting dev server on http://$(HOST):$(PORT)$(RESET)"
	@echo "   PYTHONPATH=$(PYTHONPATH)"
	@echo "   ENV_FILE=$(ENV_FILE)"
	@echo "   Press Ctrl+C to stop."
	@echo ""
	PYTHONPATH=$(PYTHONPATH) $(UVICORN) main:app \
		--host $(HOST) \
		--port $(PORT) \
		--reload \
		--reload-dir src \
		--env-file $(ENV_FILE) \
		--log-level debug

# ─────────────────────────────────────────────────────────────────────────────
# test
# ─────────────────────────────────────────────────────────────────────────────
.PHONY: test
test: _require_venv
	@echo "$(BOLD)→ Running tests$(RESET)"
	PYTHONPATH=$(PYTHONPATH) $(PYTEST) tests/ -v

.PHONY: test-cov
test-cov: _require_venv
	@echo "$(BOLD)→ Running tests with coverage$(RESET)"
	PYTHONPATH=$(PYTHONPATH) $(PYTEST) tests/ -v \
		--cov=src \
		--cov-report=term-missing \
		--cov-report=html:htmlcov
	@echo ""
	@echo "$(GREEN)✓ Coverage report: htmlcov/index.html$(RESET)"
	open htmlcov/index.html 2>/dev/null || xdg-open htmlcov/index.html 2>/dev/null || true

# ─────────────────────────────────────────────────────────────────────────────
# check  — used as CI gate
# ─────────────────────────────────────────────────────────────────────────────
.PHONY: check
check: test
	@echo "$(GREEN)✓ All checks passed$(RESET)"

# ─────────────────────────────────────────────────────────────────────────────
# stripe  — forward Stripe webhooks to local server
# ─────────────────────────────────────────────────────────────────────────────
.PHONY: stripe
stripe:
	@echo "$(BOLD)→ Forwarding Stripe webhooks to http://localhost:$(PORT)/webhook/stripe$(RESET)"
	@echo "   Copy the webhook secret printed below into .env as STRIPE_WEBHOOK_SECRET"
	@echo ""
	stripe listen --forward-to http://localhost:$(PORT)/webhook/stripe

# ─────────────────────────────────────────────────────────────────────────────
# ngrok  — expose local server for Gmail Pub/Sub callbacks
# ─────────────────────────────────────────────────────────────────────────────
.PHONY: ngrok
ngrok:
	@echo "$(BOLD)→ Exposing localhost:$(PORT) via ngrok$(RESET)"
	@echo "   Copy the https URL into .env as HITL_CALLBACK_BASE_URL"
	@echo ""
	ngrok http $(PORT)

# ─────────────────────────────────────────────────────────────────────────────
# send-test  — POST a fake Gmail Pub/Sub payload for manual testing
# Encodes a fake messageId as base64 and hits the local webhook endpoint.
# ─────────────────────────────────────────────────────────────────────────────
MSG_ID  ?= test-msg-$(shell date +%s)
B64_MSG := $(shell printf '{"emailAddress":"you@gmail.com","historyId":"12345"}' | base64)

.PHONY: send-test
send-test:
	@echo "$(BOLD)→ Sending test Pub/Sub payload$(RESET)"
	@echo "   message_id: $(MSG_ID)"
	curl -s -X POST http://$(HOST):$(PORT)/webhook/gmail \
		-H "Content-Type: application/json" \
		-d '{"message":{"data":"$(B64_MSG)","messageId":"$(MSG_ID)","publishTime":"$(shell date -u +%Y-%m-%dT%H:%M:%SZ)"}}' \
		| python3 -m json.tool || true
	@echo ""

# ─────────────────────────────────────────────────────────────────────────────
# docs  — open the HTML docs in the browser
# ─────────────────────────────────────────────────────────────────────────────
.PHONY: docs
docs:
	open requirements.html 2>/dev/null || xdg-open requirements.html 2>/dev/null || true
	open implementation-plan.html 2>/dev/null || xdg-open implementation-plan.html 2>/dev/null || true
	open call-flow.html 2>/dev/null || xdg-open call-flow.html 2>/dev/null || true

# ─────────────────────────────────────────────────────────────────────────────
# clean
# ─────────────────────────────────────────────────────────────────────────────
.PHONY: clean
clean:
	@echo "$(BOLD)→ Cleaning$(RESET)"
	find . -type d -name __pycache__ -not -path './.venv/*' -exec rm -rf {} + 2>/dev/null || true
	find . -type f -name '*.pyc'    -not -path './.venv/*' -delete 2>/dev/null || true
	find . -type f -name '.coverage' -delete 2>/dev/null || true
	rm -rf htmlcov .pytest_cache
	@echo "$(GREEN)✓ Clean$(RESET)"

# ─────────────────────────────────────────────────────────────────────────────
# internal guards
# ─────────────────────────────────────────────────────────────────────────────
.PHONY: _require_venv
_require_venv:
	@test -f $(PYTHON) || (echo "$(BOLD)Run 'make install' first$(RESET)" && exit 1)

.PHONY: _require_env
_require_env:
	@test -f $(ENV_FILE) || \
		(echo "$(BOLD)No $(ENV_FILE) found. Copy .env.example → .env and fill in secrets.$(RESET)" && exit 1)
