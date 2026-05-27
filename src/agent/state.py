"""
InvoiceProcessingState
======================
Compact state object passed between ReAct loop steps.

Each ⬦ COMPACT checkpoint populates the next group of fields and discards
raw content (email body, PDF text, LLM response, API payloads) from the
active context.  Raw data is written to the audit log only — never carried
forward past the checkpoint that produced it.

Compaction checkpoints:
  #1  post-classify  → message_id, is_invoice, sender_domain, attachment_types
  #2  post-extract   → vendor … confidence   (LLM response + PDF text discarded)
  #3  post-plan      → dedup_status … escalation_reason  (DB results discarded)
  #4  post-gate      → approval_status … amount_confirmed  (email thread discarded)
  #5  post-payment   → transaction_id … retry_count  (Stripe response discarded)
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date, datetime
from decimal import Decimal
from typing import Literal


@dataclass
class InvoiceProcessingState:
    # ── Compact #1 — post-classify ──────────────────────────────────────────
    message_id: str = ""
    is_invoice: bool = False
    sender_domain: str = ""
    attachment_types: list[str] = field(default_factory=list)

    # ── Compact #2 — post-extract ────────────────────────────────────────────
    # NOTE: amount_due MUST be Decimal, never float — no precision loss allowed.
    vendor: str | None = None
    invoice_id: str | None = None
    amount_due: Decimal | None = None
    currency: str | None = None          # ISO 4217, e.g. "USD"
    due_date: date | None = None
    payment_ref: str | None = None
    # Per-field confidence: keys match field names above, values in [0.0, 1.0]
    confidence: dict[str, float] = field(default_factory=dict)

    # ── Compact #3 — post-plan ───────────────────────────────────────────────
    dedup_status: Literal["new", "duplicate", "superseded"] | None = None
    payee_id: str | None = None
    payment_date: date | None = None
    escalation_reason: str | None = None   # set when agent cannot proceed alone

    # ── Compact #4 — post-gate ───────────────────────────────────────────────
    approval_status: Literal["pending", "approved", "rejected", "timeout"] = "pending"
    approved_by: str | None = None         # "auto" or user identifier
    approved_at: datetime | None = None
    amount_confirmed: Decimal | None = None  # user may edit amount at approval

    # ── Compact #5 — post-payment ────────────────────────────────────────────
    transaction_id: str | None = None
    payment_status: Literal["pending", "succeeded", "failed"] = "pending"
    retry_count: int = 0

    # ── Helpers ──────────────────────────────────────────────────────────────

    def is_blocked(self) -> bool:
        """Return True if a checkpoint set escalation_reason or a terminal status."""
        if self.escalation_reason:
            return True
        if self.dedup_status in ("duplicate", "superseded"):
            return True
        if self.approval_status in ("rejected", "timeout"):
            return True
        return False

    def low_confidence_fields(self, threshold: float = 0.85) -> list[str]:
        """Return field names whose confidence is below the given threshold."""
        return [k for k, v in self.confidence.items() if v < threshold]

    def critical_fields_present(self) -> bool:
        """Return True when the minimum required fields for payment are set."""
        return all([
            self.vendor,
            self.amount_due is not None,
            self.due_date is not None,
            self.payee_id,
        ])
