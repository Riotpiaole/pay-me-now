"""
orchestrator.py
===============
ReAct loop entry point.  One call to run_loop() processes one invoice email
end-to-end.  Langfuse tracing wraps the entire lifecycle:

  Trace: invoice_processing
    Span: perceive
    Span: reason
    Span: plan
    Span: gate         ← ends with status WAITING after approval request sent
    Span: act
    Span: verify

The gate span is special: it is opened here, the trace_id + gate_span_id are
persisted to the DB, and the span is closed by notifications/callback_handler.py
when the user responds (possibly hours later, in a separate process).

Compact checkpoints are recorded as Langfuse events on their parent span so
they appear as timeline markers in the trace detail view.
"""

from __future__ import annotations

import dataclasses
from datetime import date, datetime

from agent.state import InvoiceProcessingState
from agent.tracer import get_langfuse, flush

# Step imports (stubs resolved as each phase is built)
from extraction.classifier import classify
from extraction.extractor import extract_invoice_fields
from extraction.pdf_parser import extract_text
from store.dedup import check_duplicate
from payees.registry import match_payee
from agent.scheduler import compute_payment_date
from notifications.hitl import send_approval_request
from store.invoice_store import persist_invoice, update_trace_ids


def run_loop(message_id: str, raw_email: "RawEmail") -> InvoiceProcessingState:  # noqa: F821
    """
    Entry point for the ReAct loop.  Called by the queue worker after a
    webhook fires.  Returns the final InvoiceProcessingState.
    """
    lf = get_langfuse()
    state = InvoiceProcessingState(message_id=message_id)

    # ── Root trace ──────────────────────────────────────────────────────────
    # Use a deterministic trace ID so duplicate webhook deliveries map to the
    # same trace (Langfuse deduplicates on trace ID).
    trace = lf.trace(
        name="invoice_processing",
        id=f"invoice-{message_id}",
        input={"message_id": message_id},
        metadata={
            "sender": raw_email.sender,
            "subject": raw_email.subject,
        },
        # Tags make it easy to filter in Langfuse UI
        tags=["invoice", "payment"],
    )

    try:
        # ── PERCEIVE ────────────────────────────────────────────────────────
        with _span(trace, "perceive") as perceive_span:
            is_invoice, confidence = classify(raw_email, span=perceive_span)
            state.is_invoice = is_invoice
            state.sender_domain = raw_email.sender.split("@")[-1]
            state.attachment_types = [a.mime_type for a in raw_email.attachments]

            # ⬦ Compact #1
            perceive_span.event(
                name="compact_1",
                metadata=_compact(state, ["message_id", "is_invoice",
                                          "sender_domain", "attachment_types"]),
            )

            if not state.is_invoice:
                trace.update(output={"result": "not_invoice"}, level="DEFAULT")
                return state

        # ── REASON ──────────────────────────────────────────────────────────
        with _span(trace, "reason") as reason_span:
            pdf_text = ""
            if raw_email.attachments:
                pdf_text = extract_text(raw_email.attachments[0].content)

            extracted = extract_invoice_fields(
                email_body=raw_email.body_text,
                pdf_text=pdf_text,
                span=reason_span,          # extractor logs generation here
            )
            state.vendor       = extracted.vendor
            state.invoice_id   = extracted.invoice_id
            state.amount_due   = extracted.amount_due   # always Decimal
            state.currency     = extracted.currency
            state.due_date     = extracted.due_date
            state.payment_ref  = extracted.payment_ref
            state.confidence   = extracted.confidence

            low = state.low_confidence_fields(threshold=0.85)
            if low:
                state.escalation_reason = f"low_confidence: {low}"

            # ⬦ Compact #2
            reason_span.event(
                name="compact_2",
                metadata=_compact(state, ["vendor", "invoice_id", "amount_due",
                                          "currency", "due_date", "payment_ref",
                                          "confidence", "escalation_reason"]),
            )

            if state.is_blocked():
                trace.update(output={"result": "escalated", "reason": state.escalation_reason},
                             level="WARNING")
                return state

            # Update trace metadata now that we know the vendor
            trace.update(
                metadata={
                    "vendor": state.vendor,
                    "invoice_id": state.invoice_id,
                    "amount_due": str(state.amount_due),
                    "currency": state.currency,
                },
            )

        # ── PLAN ────────────────────────────────────────────────────────────
        with _span(trace, "plan") as plan_span:
            dedup = check_duplicate(state, span=plan_span)
            state.dedup_status = dedup

            if state.is_blocked():
                plan_span.event(name="duplicate_detected",
                                metadata={"invoice_id": state.invoice_id})
                trace.update(output={"result": "duplicate"}, level="DEFAULT")
                return state

            payee_id = match_payee(state.vendor, span=plan_span)
            if payee_id is None:
                state.escalation_reason = "unknown_vendor"
                plan_span.event(name="unknown_vendor",
                                metadata={"vendor": state.vendor})
                trace.update(output={"result": "escalated", "reason": "unknown_vendor"},
                             level="WARNING")
                return state

            state.payee_id     = payee_id
            state.payment_date = compute_payment_date(state.due_date, buffer_days=2)

            # ⬦ Compact #3
            plan_span.event(
                name="compact_3",
                metadata=_compact(state, ["dedup_status", "payee_id",
                                          "payment_date", "escalation_reason"]),
            )

        # ── GATE — approval request (span stays open until callback) ────────
        # We open the span, persist its ID, then return.  The callback handler
        # closes it when the user responds.
        gate_span = trace.span(name="gate", input=_compact(state, [
            "vendor", "amount_due", "currency", "payment_date", "payee_id",
        ]))

        # Persist invoice + Langfuse IDs so the callback can resume the trace
        invoice_db_id = persist_invoice(state)
        update_trace_ids(
            invoice_db_id=invoice_db_id,
            trace_id=trace.id,
            gate_span_id=gate_span.id,
        )

        send_approval_request(state, invoice_db_id=invoice_db_id)
        gate_span.event(name="approval_request_sent",
                        metadata={"invoice_db_id": invoice_db_id})

        # Loop suspends here — act/verify continue in callback_handler.py
        trace.update(output={"result": "awaiting_approval"})
        return state

    except Exception as exc:
        trace.update(status_message=str(exc), level="ERROR")
        raise
    finally:
        flush()


# ── Helpers ──────────────────────────────────────────────────────────────────

class _span:
    """Context manager: opens a Langfuse span, closes it (with status) on exit."""

    def __init__(self, trace, name: str):
        self._trace = trace
        self._name = name
        self._span = None

    def __enter__(self):
        self._span = self._trace.span(name=self._name)
        return self._span

    def __exit__(self, exc_type, exc_val, exc_tb):
        if exc_type:
            self._span.end(level="ERROR", status_message=str(exc_val))
        else:
            self._span.end(level="DEFAULT")
        return False  # don't suppress exceptions


def _compact(state: InvoiceProcessingState, fields: list[str]) -> dict:
    """Extract a named subset of state fields as a plain dict for Langfuse metadata."""
    d = dataclasses.asdict(state)
    return {k: str(v) if not isinstance(v, (str, int, float, bool, type(None), dict, list))
            else v
            for k, v in d.items() if k in fields}
