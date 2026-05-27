# Pay Me On Time

An autonomous ReAct agent that reads your Gmail, identifies the latest invoice per vendor, and executes payment — with a human-in-the-loop approval gate before any money moves.

---

## How it works

```
Gmail Pub/Sub → Perceive → Reason → Plan → Gate → Act → Verify
                   ⬦#1       ⬦#2     ⬦#3    ⬦#4    ⬦#5
```

1. **Perceive** — Gmail push webhook fires; agent fetches the email and classifies it (rule-based first, LLM fallback via Claude Haiku)
2. **Reason** — Claude Sonnet extracts `vendor`, `invoice_id`, `amount_due`, `currency`, `due_date`, `payment_ref` from the email body + PDF attachment
3. **Plan** — dedup check, payee registry lookup, payment date scheduling
4. **Gate** — sends an approval email with Approve / Reject links; waits for human response
5. **Act** — executes payment via Stripe with idempotency key (safe to retry)
6. **Verify** — marks invoice paid, writes audit log, sends confirmation

Between each step an `InvoiceProcessingState` compact checkpoint is recorded — raw content (email body, PDF text, LLM responses) is discarded from the active context and only the structured state object is carried forward.

Full trace of every run is visible in **[Langfuse Cloud](https://cloud.langfuse.com)**.

---

## Quick start

```bash
# 1 — install
make install

# 2 — copy secrets
cp .env.example .env
# fill in: ANTHROPIC_API_KEY, LANGFUSE_*, STRIPE_*, SENDGRID_*, GOOGLE_*

# 3 — start dev server
make dev
```

The server starts at `http://127.0.0.1:8000` with hot-reload.

---

## Make targets

| Command | Description |
|---|---|
| `make dev` | Start FastAPI + uvicorn (hot-reload, loads `.env`) |
| `make test` | Run all unit tests |
| `make test-cov` | Tests + HTML coverage report (auto-opens) |
| `make check` | Tests + lint — CI gate |
| `make install` | Create `.venv` + install `requirements.txt` |
| `make send-test` | POST a fake Gmail Pub/Sub payload to `/webhook/gmail` |
| `make stripe` | Forward Stripe webhooks to localhost via Stripe CLI |
| `make ngrok` | Expose `localhost:8000` via ngrok (needed for Gmail callbacks) |
| `make docs` | Open `requirements.html`, `implementation-plan.html`, `call-flow.html` |
| `make clean` | Remove `__pycache__`, `.pyc`, coverage artefacts |

---

## Project structure

```
src/
├── main.py                      # FastAPI app, router mounts
├── agent/
│   ├── orchestrator.py          # ReAct loop entry point
│   ├── state.py                 # InvoiceProcessingState — compact state object
│   ├── tracer.py                # Langfuse singleton (cloud.langfuse.com)
│   └── scheduler.py             # Payment date computation
├── extraction/
│   ├── classifier.py            # Rule-based + LLM invoice classifier
│   ├── extractor.py             # Claude field extraction (Sonnet)
│   └── pdf_parser.py            # pdfplumber text extraction
├── trigger/
│   ├── webhook_receiver.py      # Gmail Pub/Sub push endpoint
│   ├── queue.py                 # SQLite work queue
│   ├── queue_worker.py          # Queue consumer
│   └── email_fetcher.py         # Gmail API client
├── store/
│   ├── invoice_store.py         # Invoice CRUD + mark_paid
│   ├── dedup.py                 # Duplicate / superseded detection
│   └── audit_log.py             # Immutable append-only audit log
├── payees/
│   └── registry.py              # Vendor → payee_id lookup
├── payment/
│   ├── adapter.py               # Abstract payment interface
│   └── stripe_adapter.py        # Stripe PaymentIntent + retry logic
└── notifications/
    ├── hitl.py                  # Approval email sender (HMAC-signed links)
    ├── callback_handler.py      # Approve/reject handler, resumes Langfuse trace
    └── notifier.py              # Payment confirmation sender

tests/
└── unit/
    └── test_state_compaction.py  # 22 tests — compact checkpoint correctness
```

---

## Environment variables

Copy `.env.example` → `.env`. Required keys:

| Variable | Description |
|---|---|
| `ANTHROPIC_API_KEY` | Claude API key |
| `LANGFUSE_PUBLIC_KEY` | Langfuse Cloud public key (`pk-lf-…`) |
| `LANGFUSE_SECRET_KEY` | Langfuse Cloud secret key (`sk-lf-…`) |
| `LANGFUSE_HOST` | `https://cloud.langfuse.com` |
| `GOOGLE_CLIENT_ID` | Google OAuth client ID |
| `GOOGLE_CLIENT_SECRET` | Google OAuth client secret |
| `STRIPE_SECRET_KEY` | Stripe secret key (`sk_test_…` for staging) |
| `STRIPE_WEBHOOK_SECRET` | Stripe webhook signing secret (`whsec_…`) |
| `SENDGRID_API_KEY` | SendGrid API key for notification emails |
| `HITL_TOKEN_SECRET` | 32-byte secret for HMAC-signing approval links |
| `DATABASE_ENCRYPTION_KEY` | 32-byte Fernet key for invoice store encryption |

> **Never commit `.env` or any file containing real secrets.**

Agent behaviour flags (safe defaults shown):

```env
SHADOW_MODE=false          # true = classify + extract but never pay
AUTO_APPROVE_THRESHOLD=0   # USD; 0 = always ask human (recommended for prod)
PAYMENT_BUFFER_DAYS=2      # days before due date to schedule payment
HITL_TIMEOUT_HOURS=24      # hours before an approval request expires
```

---

## Observability

Every invoice run produces a Langfuse trace:

```
TRACE  invoice_processing  (id = "invoice-{gmail_message_id}")
  SPAN   perceive
    SPAN     classify_email
      EVENT    rule_filter
      GEN      classify_llm_fallback       ← claude-3-haiku (if needed)
    EVENT    compact_1
  SPAN   reason
    GEN      extract_invoice_fields        ← claude-3-5-sonnet
    GEN      extract_invoice_fields_retry  ← (if low confidence)
    EVENT    compact_2
  SPAN   plan
    EVENT    compact_3
  SPAN   gate   ← left open until user responds
  ╌╌╌╌╌ async gap (hours) ╌╌╌╌╌
  SPAN   gate   ← resumed + closed by callback_handler.py
  EVENT  compact_4
  SPAN   act
    EVENT    compact_5
  SPAN   verify
```

The trace ID is deterministic (`invoice-{message_id}`) so webhook retries never create duplicate traces.

---

## Running tests

```bash
make test         # 22 unit tests, ~0.01s
make test-cov     # + HTML coverage report
```

Tests cover:

- `InvoiceProcessingState` has no raw content attributes (compact boundary enforced)
- `amount_due` is always `Decimal`, never `float` (precision preserved)
- All compact #2 fields present; `confidence` dict covers every extracted field
- `is_blocked()` returns `True` for duplicate / rejected / timeout; `False` for approved new invoice

---

## Manual testing workflow

```bash
# Terminal 1 — dev server
make dev

# Terminal 2 — forward Stripe webhooks
make stripe

# Terminal 3 — expose to internet for Gmail callbacks
make ngrok
# copy the https URL → .env HITL_CALLBACK_BASE_URL

# Trigger the agent manually (no real email needed)
make send-test
```

---

## Docs

| File | Description |
|---|---|
| `requirements.html` | Product requirements, agentic pattern, evaluation strategy |
| `implementation-plan.html` | 7-phase build plan with gates and test requirements |
| `call-flow.html` | Full call-flow trace with Langfuse annotations |

Open all three: `make docs`
