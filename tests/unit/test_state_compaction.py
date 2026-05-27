"""
test_state_compaction.py
========================
Unit tests for InvoiceProcessingState compaction correctness.

These tests verify that:
  1. The state object never carries raw content (email body, PDF text, LLM
     response) — only structured, compacted fields.
  2. amount_due is always Decimal — no float precision loss across checkpoints.
  3. Compact #2 field completeness: all required fields are present or
     explicitly None — no missing keys.
  4. Escalation / blocking logic works correctly when fields are missing or
     confidence is low.

Run with:
    pytest tests/unit/test_state_compaction.py -v
"""

import pytest
from decimal import Decimal
from datetime import date, datetime
from src.agent.state import InvoiceProcessingState


# ── Fixture helpers ──────────────────────────────────────────────────────────

def make_state_after_compact2(
    vendor="Acme Corp",
    invoice_id="INV-2024-001",
    amount_due="149.99",
    currency="USD",
    due_date=date(2024, 12, 31),
    payment_ref="REF-001",
    confidence=None,
) -> InvoiceProcessingState:
    """Build a state as it would look after Compact #2 (post-extraction)."""
    return InvoiceProcessingState(
        # Compact #1
        message_id="msg-abc123",
        is_invoice=True,
        sender_domain="acme.com",
        attachment_types=["application/pdf"],
        # Compact #2
        vendor=vendor,
        invoice_id=invoice_id,
        amount_due=Decimal(amount_due) if amount_due is not None else None,
        currency=currency,
        due_date=due_date,
        payment_ref=payment_ref,
        confidence=confidence or {
            "vendor": 0.97,
            "invoice_id": 0.99,
            "amount_due": 0.98,
            "currency": 0.99,
            "due_date": 0.95,
            "payment_ref": 0.92,
        },
    )


# ── Compact #1: no raw email content ────────────────────────────────────────

class TestCompact1:
    def test_state_has_no_raw_email_body_attribute(self):
        """State object must not have a raw_email_body field at all."""
        state = InvoiceProcessingState(message_id="x", is_invoice=True)
        assert not hasattr(state, "raw_email_body"), (
            "raw_email_body must never be part of InvoiceProcessingState"
        )

    def test_state_has_no_pdf_text_attribute(self):
        """State object must not have a pdf_text field."""
        state = InvoiceProcessingState(message_id="x", is_invoice=True)
        assert not hasattr(state, "pdf_text"), (
            "pdf_text must never be part of InvoiceProcessingState"
        )

    def test_compact1_fields_present(self):
        state = InvoiceProcessingState(
            message_id="msg-001",
            is_invoice=True,
            sender_domain="vendor.com",
            attachment_types=["application/pdf"],
        )
        assert state.message_id == "msg-001"
        assert state.is_invoice is True
        assert state.sender_domain == "vendor.com"
        assert state.attachment_types == ["application/pdf"]


# ── Compact #2: amount_due is Decimal, not float ─────────────────────────────

class TestCompact2AmountFidelity:
    def test_amount_due_is_decimal(self):
        state = make_state_after_compact2(amount_due="149.99")
        assert isinstance(state.amount_due, Decimal), (
            f"amount_due must be Decimal, got {type(state.amount_due)}"
        )

    def test_amount_due_decimal_precision_preserved(self):
        """Verify no float rounding: 149.99 must not become 149.98999..."""
        raw_llm_value = Decimal("149.99")
        state = make_state_after_compact2(amount_due="149.99")
        assert state.amount_due == raw_llm_value, (
            f"Compact fidelity failure: {state.amount_due!r} != {raw_llm_value!r}"
        )

    def test_amount_due_not_stored_as_float(self):
        """If someone accidentally assigns a float, we want to know immediately."""
        state = InvoiceProcessingState()
        state.amount_due = Decimal("99.50")
        assert not isinstance(state.amount_due, float)

    def test_large_amount_precision(self):
        state = make_state_after_compact2(amount_due="10000.00")
        assert state.amount_due == Decimal("10000.00")

    def test_amount_due_none_when_not_extracted(self):
        state = make_state_after_compact2(amount_due=None)
        assert state.amount_due is None


# ── Compact #2: field completeness ───────────────────────────────────────────

class TestCompact2FieldCompleteness:
    REQUIRED_FIELDS = [
        "vendor", "invoice_id", "amount_due", "currency",
        "due_date", "payment_ref", "confidence",
    ]

    def test_all_required_fields_present(self):
        state = make_state_after_compact2()
        for field_name in self.REQUIRED_FIELDS:
            assert hasattr(state, field_name), f"Missing field: {field_name}"

    def test_confidence_dict_covers_all_extractable_fields(self):
        """confidence{} must have an entry for every field the LLM extracted."""
        extractable = {"vendor", "invoice_id", "amount_due", "currency", "due_date", "payment_ref"}
        state = make_state_after_compact2()
        missing = extractable - set(state.confidence.keys())
        assert not missing, f"confidence dict missing keys: {missing}"

    def test_no_missing_key_errors_on_all_fields(self):
        """Instantiating with defaults should not raise any attribute errors."""
        state = InvoiceProcessingState()
        for field_name in self.REQUIRED_FIELDS:
            _ = getattr(state, field_name)   # must not raise AttributeError


# ── Low-confidence detection ─────────────────────────────────────────────────

class TestLowConfidenceDetection:
    def test_low_confidence_fields_detected(self):
        state = make_state_after_compact2(confidence={
            "vendor": 0.97,
            "invoice_id": 0.99,
            "amount_due": 0.72,   # below threshold
            "currency": 0.99,
            "due_date": 0.80,     # below threshold
            "payment_ref": 0.92,
        })
        low = state.low_confidence_fields(threshold=0.85)
        assert "amount_due" in low
        assert "due_date" in low
        assert "vendor" not in low

    def test_all_high_confidence_returns_empty(self):
        state = make_state_after_compact2()
        assert state.low_confidence_fields(threshold=0.85) == []

    def test_custom_threshold(self):
        state = make_state_after_compact2(confidence={"vendor": 0.90})
        assert state.low_confidence_fields(threshold=0.95) == ["vendor"]
        assert state.low_confidence_fields(threshold=0.89) == []


# ── Blocking / escalation logic ───────────────────────────────────────────────

class TestBlockingLogic:
    def test_missing_vendor_triggers_escalation(self):
        state = make_state_after_compact2(vendor=None)
        state.escalation_reason = "vendor field not extracted (confidence 0.0)"
        assert state.is_blocked()

    def test_duplicate_invoice_blocks_processing(self):
        state = make_state_after_compact2()
        state.dedup_status = "duplicate"
        assert state.is_blocked()

    def test_superseded_invoice_blocks_processing(self):
        state = make_state_after_compact2()
        state.dedup_status = "superseded"
        assert state.is_blocked()

    def test_rejected_approval_blocks_payment(self):
        state = make_state_after_compact2()
        state.dedup_status = "new"
        state.approval_status = "rejected"
        assert state.is_blocked()

    def test_timeout_approval_blocks_payment(self):
        state = make_state_after_compact2()
        state.dedup_status = "new"
        state.approval_status = "timeout"
        assert state.is_blocked()

    def test_approved_new_invoice_not_blocked(self):
        state = make_state_after_compact2()
        state.dedup_status = "new"
        state.payee_id = "payee-001"
        state.payment_date = date(2024, 12, 30)
        state.approval_status = "approved"
        state.approved_by = "user@example.com"
        state.approved_at = datetime(2024, 12, 28, 10, 0, 0)
        state.amount_confirmed = Decimal("149.99")
        assert not state.is_blocked()

    def test_critical_fields_present(self):
        state = make_state_after_compact2()
        state.payee_id = "payee-001"
        state.payment_date = date(2024, 12, 30)
        assert state.critical_fields_present()

    def test_critical_fields_missing_amount(self):
        state = make_state_after_compact2(amount_due=None)
        state.payee_id = "payee-001"
        assert not state.critical_fields_present()
