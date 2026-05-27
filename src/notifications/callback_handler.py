"""
callback_handler.py
===================
Handles the user's approve/reject response from the HITL notification email.

This runs in a SEPARATE HTTP request — potentially hours after run_loop()
was called.  We resume the existing Langfuse trace by fetching the stored
trace_id and gate_span_id from the DB and attaching new spans to them.

Langfuse supports this via the low-level client:
  lf.span(trace_id=stored_trace_id, name="receive_approval", ...)

This closes the gate span, then either:
  - Continues to act → verify (payment + audit) with new spans on same trace
  - Ends the trace with result=rejected/timeout
"""

from __future__ import annotations

import os
from datetime import datetime
from decimal import Decimal

from agent.state import InvoiceProcessingState
from agent.tracer import get_langfuse, flush
from store.invoice_store import (
    load_invoice_state,
    get_trace_ids,
    mark_paid,
)
from payment.adapter import pay
from store.audit_log import append as append_audit
from notifications.notifier import send_confirmation


def receive_approval(
    invoice_db_id: str,
    action: str,               # "approved" | "rejected"
    approved_by: str,          # user identifier from callback URL token
    amount_override: Decimal | None = None,
) -> None:
    """
    Called by the webhook callback endpoint when the user clicks
    Approve / Reject in the notification email.

    Resumes the Langfuse trace and either executes payment or closes rejected.
    """
    lf = get_langfuse()

    # ── Reload state + Langfuse IDs from DB ─────────────────────────────
    state: InvoiceProcessingState = load_invoice_state(invoice_db_id)
    trace_id, gate_span_id = get_trace_ids(invoice_db_id)

    # ── Close the gate span (opened in orchestrator.py) ─────────────────
    # Attach to the existing span by ID — this is a Langfuse "stateful" update.
    gate_span = lf.span(
        trace_id=trace_id,
        id=gate_span_id,
        name="gate",            # must match the name used when the span was opened
        output={
            "action": action,
            "approved_by": approved_by,
            "amount_override": str(amount_override) if amount_override else None,
        },
        level="DEFAULT" if action == "approved" else "WARNING",
    )
    gate_span.end()

    # ── Update state — Compact #4 ────────────────────────────────────────
    state.approval_status  = action           # type: ignore[assignment]
    state.approved_by      = approved_by
    state.approved_at      = datetime.utcnow()
    state.amount_confirmed = amount_override or state.amount_due

    # Record compact #4 as an event on the trace (not a child span)
    lf.event(
        trace_id=trace_id,
        name="compact_4",
        metadata={
            "approval_status":  state.approval_status,
            "approved_by":      state.approved_by,
            "amount_confirmed": str(state.amount_confirmed),
        },
    )

    if state.is_blocked():
        # Rejected or timeout — close trace
        lf.trace(id=trace_id).update(
            output={"result": state.approval_status},
            level="WARNING",
        )
        flush()
        return

    # ── ACT ──────────────────────────────────────────────────────────────
    act_span = lf.span(trace_id=trace_id, name="act")

    try:
        result = pay(
            payee_id=state.payee_id,
            amount=state.amount_confirmed,
            currency=state.currency,
            idempotency_key=f"{invoice_db_id}-attempt-{state.retry_count}",
            span=act_span,          # stripe_adapter logs child span here
        )
        state.transaction_id  = result.transaction_id
        state.payment_status  = result.status
        state.retry_count     = result.retry_count

        act_span.event(
            name="compact_5",
            metadata={
                "transaction_id": state.transaction_id,
                "payment_status": state.payment_status,
                "retry_count":    state.retry_count,
            },
        )
        act_span.end(level="DEFAULT" if result.status == "succeeded" else "ERROR")

    except Exception as exc:
        act_span.end(level="ERROR", status_message=str(exc))
        lf.trace(id=trace_id).update(output={"result": "payment_error"}, level="ERROR")
        flush()
        raise

    # ── VERIFY ───────────────────────────────────────────────────────────
    verify_span = lf.span(trace_id=trace_id, name="verify")

    mark_paid(state)
    append_audit(state)
    send_confirmation(state)

    verify_span.end(level="DEFAULT")

    # Close the root trace with final output
    lf.trace(id=trace_id).update(
        output={
            "result":         "paid",
            "transaction_id": state.transaction_id,
            "amount_paid":    str(state.amount_confirmed),
            "vendor":         state.vendor,
        },
        level="DEFAULT",
    )

    flush()
