"""
classifier.py
=============
Invoice classification — decides whether an incoming email is an invoice.

Strategy (cheapest path first):
  1. Rule-based filter:  sender domain allowlist, subject keywords, attachment MIME types.
     If result is conclusive (high confidence), return immediately — no LLM call.
  2. LLM fallback:       only if rules are inconclusive.  Tracked as a Langfuse Generation.

Langfuse: a Span is created for the overall classification step.
If the LLM fallback fires, a Generation child is added to that span.
"""

from __future__ import annotations

import os
import re

import anthropic
from langfuse.client import StatefulSpanClient

# ── Domain / keyword configuration (extend as needed) ────────────────────────

INVOICE_DOMAINS: set[str] = {
    "stripe.com", "paypal.com", "xero.com", "quickbooks.com",
    "freshbooks.com", "wave.com", "invoiceninja.com",
}

INVOICE_SUBJECT_KEYWORDS: list[str] = [
    "invoice", "receipt", "payment due", "bill", "statement",
    "order confirmation", "tax invoice",
]

INVOICE_MIME_TYPES: set[str] = {
    "application/pdf",
    "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
    "text/html",
}

CLASSIFIER_MODEL = "claude-3-haiku-20240307"   # cheapest model for binary classification


def classify(
    email: "RawEmail",  # noqa: F821
    span: StatefulSpanClient | None = None,
) -> tuple[bool, float]:
    """
    Returns (is_invoice: bool, confidence: float).
    Creates a child span on the provided parent for timing visibility.
    """
    classify_span = span.span(name="classify_email") if span else None

    try:
        # ── Step 1: rule-based ───────────────────────────────────────────
        rule_result = _rule_based(email)

        if classify_span:
            classify_span.event(
                name="rule_filter",
                metadata={
                    "domain_match": email.sender.split("@")[-1] in INVOICE_DOMAINS,
                    "subject_match": _subject_matches(email.subject),
                    "attachment_match": any(a.mime_type in INVOICE_MIME_TYPES
                                            for a in email.attachments),
                    "rule_confidence": rule_result[1],
                },
            )

        if rule_result[1] >= 0.9:
            # High-confidence rule match — skip LLM
            return rule_result

        # ── Step 2: LLM fallback ─────────────────────────────────────────
        is_invoice, confidence = _llm_classify(email, parent_span=classify_span)
        return is_invoice, confidence

    finally:
        if classify_span:
            classify_span.end()


# ── Rule-based classifier ────────────────────────────────────────────────────

def _rule_based(email: "RawEmail") -> tuple[bool, float]:  # noqa: F821
    domain = email.sender.split("@")[-1].lower()
    signals: list[float] = []

    if domain in INVOICE_DOMAINS:
        signals.append(1.0)

    if _subject_matches(email.subject):
        signals.append(0.9)

    if any(a.mime_type in INVOICE_MIME_TYPES for a in email.attachments):
        signals.append(0.7)

    if not signals:
        return False, 0.1   # no signals → almost certainly not an invoice

    confidence = max(signals)
    return confidence >= 0.7, confidence


def _subject_matches(subject: str) -> bool:
    s = subject.lower()
    return any(kw in s for kw in INVOICE_SUBJECT_KEYWORDS)


# ── LLM fallback ─────────────────────────────────────────────────────────────

def _llm_classify(
    email: "RawEmail",  # noqa: F821
    parent_span: StatefulSpanClient | None,
) -> tuple[bool, float]:
    """Call Claude Haiku for a binary invoice/not-invoice decision."""
    client = anthropic.Anthropic(api_key=os.environ["ANTHROPIC_API_KEY"])

    prompt = (
        f"Subject: {email.subject}\n"
        f"From: {email.sender}\n"
        f"Attachments: {[a.mime_type for a in email.attachments]}\n\n"
        "Is this email an invoice or payment request? "
        'Reply with JSON: {"is_invoice": true/false, "confidence": 0.0-1.0}'
    )

    generation = None
    if parent_span:
        generation = parent_span.generation(
            name="classify_llm_fallback",
            model=CLASSIFIER_MODEL,
            input=prompt,
            metadata={"reason": "rule_confidence_below_threshold"},
        )

    message = client.messages.create(
        model=CLASSIFIER_MODEL,
        max_tokens=64,
        messages=[{"role": "user", "content": prompt}],
    )

    raw = message.content[0].text

    if generation:
        generation.end(
            output=raw,
            usage={
                "input":  message.usage.input_tokens,
                "output": message.usage.output_tokens,
                "total":  message.usage.input_tokens + message.usage.output_tokens,
            },
        )

    import json
    try:
        data = json.loads(raw)
        return bool(data.get("is_invoice", False)), float(data.get("confidence", 0.5))
    except (json.JSONDecodeError, KeyError):
        return False, 0.0
