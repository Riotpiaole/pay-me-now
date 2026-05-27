"""
extractor.py
============
LLM-based invoice field extraction using the Claude API.
Langfuse tracks this as a Generation — recording model, token usage,
input prompt, and structured output in the Langfuse trace.
"""

from __future__ import annotations

import json
import os
from dataclasses import dataclass
from decimal import Decimal

import anthropic
from langfuse.client import StatefulSpanClient


EXTRACTION_MODEL = "claude-3-5-sonnet-20241022"

SYSTEM_PROMPT = """\
You are an invoice data extraction assistant.
Given the text of an invoice email and/or attached PDF, extract the following fields.
Return ONLY a JSON object with exactly these keys:
  vendor, invoice_id, amount_due, currency, due_date, payment_ref,
  confidence_vendor, confidence_invoice_id, confidence_amount_due,
  confidence_currency, confidence_due_date, confidence_payment_ref

Rules:
- amount_due: the total amount the recipient owes NOW (after credits, taxes). String, 2 decimal places.
- due_date: ISO 8601 (YYYY-MM-DD). Null if not present.
- currency: ISO 4217 code (e.g. "USD"). Infer from symbols if not explicit.
- confidence_*: float 0.0–1.0. Use 0.0 when field is absent or ambiguous.
- Use null for any field you cannot determine.
"""


@dataclass
class ExtractionResult:
    vendor: str | None
    invoice_id: str | None
    amount_due: Decimal | None      # MUST be Decimal, never float
    currency: str | None
    due_date: object | None         # datetime.date
    payment_ref: str | None
    confidence: dict[str, float]


def extract_invoice_fields(
    email_body: str,
    pdf_text: str,
    span: StatefulSpanClient | None = None,
) -> ExtractionResult:
    """
    Call the Claude API to extract invoice fields.
    Creates a Langfuse Generation child of the provided span, recording:
      - model name
      - full prompt (system + user content)
      - raw LLM output
      - token usage (input / output / total)
    """
    client = anthropic.Anthropic(api_key=os.environ["ANTHROPIC_API_KEY"])
    user_content = _build_user_content(email_body, pdf_text)

    # ── Open Langfuse Generation ─────────────────────────────────────────
    generation = None
    if span:
        generation = span.generation(
            name="extract_invoice_fields",
            model=EXTRACTION_MODEL,
            input=[
                {"role": "system", "content": SYSTEM_PROMPT},
                {"role": "user",   "content": user_content},
            ],
            metadata={"email_body_len": len(email_body), "pdf_text_len": len(pdf_text)},
        )

    # ── Claude API call ──────────────────────────────────────────────────
    message = client.messages.create(
        model=EXTRACTION_MODEL,
        max_tokens=1024,
        system=SYSTEM_PROMPT,
        messages=[{"role": "user", "content": user_content}],
    )

    raw_output = message.content[0].text

    # ── Close Generation with output + token usage ───────────────────────
    if generation:
        generation.end(
            output=raw_output,
            usage={
                "input":  message.usage.input_tokens,
                "output": message.usage.output_tokens,
                "total":  message.usage.input_tokens + message.usage.output_tokens,
            },
            level="DEFAULT",
        )

    return _parse_llm_output(raw_output)


# ── Retry on low confidence ───────────────────────────────────────────────────

def retry_low_confidence(
    email_body: str,
    pdf_text: str,
    low_fields: list[str],
    span: StatefulSpanClient | None = None,
) -> ExtractionResult:
    """
    Re-call extraction with an explicit prompt asking the model to focus on
    the fields that had low confidence.  Max 1 retry call.
    """
    focused_prompt = (
        f"The previous extraction had low confidence on: {', '.join(low_fields)}.\n"
        "Please re-examine the invoice carefully and try to resolve these fields.\n\n"
        + _build_user_content(email_body, pdf_text)
    )

    generation = None
    if span:
        generation = span.generation(
            name="extract_invoice_fields_retry",
            model=EXTRACTION_MODEL,
            input=focused_prompt,
            metadata={"retry_for_fields": low_fields},
        )

    client = anthropic.Anthropic(api_key=os.environ["ANTHROPIC_API_KEY"])
    message = client.messages.create(
        model=EXTRACTION_MODEL,
        max_tokens=1024,
        system=SYSTEM_PROMPT,
        messages=[{"role": "user", "content": focused_prompt}],
    )

    raw_output = message.content[0].text

    if generation:
        generation.end(
            output=raw_output,
            usage={
                "input":  message.usage.input_tokens,
                "output": message.usage.output_tokens,
                "total":  message.usage.input_tokens + message.usage.output_tokens,
            },
        )

    return _parse_llm_output(raw_output)


# ── Private helpers ───────────────────────────────────────────────────────────

def _build_user_content(email_body: str, pdf_text: str) -> str:
    parts = ["=== EMAIL BODY ===", email_body]
    if pdf_text.strip():
        parts += ["", "=== PDF TEXT ===", pdf_text]
    return "\n".join(parts)


def _parse_llm_output(raw: str) -> ExtractionResult:
    """Parse the LLM JSON output into a typed ExtractionResult."""
    from datetime import date as date_type

    try:
        data = json.loads(raw)
    except json.JSONDecodeError:
        # Attempt to extract JSON block if the model wrapped it in markdown
        import re
        match = re.search(r"\{.*\}", raw, re.DOTALL)
        data = json.loads(match.group()) if match else {}

    # amount_due → Decimal (never float)
    amount_raw = data.get("amount_due")
    amount_due = Decimal(str(amount_raw)) if amount_raw is not None else None

    # due_date → datetime.date
    due_date = None
    if data.get("due_date"):
        try:
            due_date = date_type.fromisoformat(data["due_date"])
        except ValueError:
            pass

    confidence = {
        field: float(data.get(f"confidence_{field}", 0.0))
        for field in ("vendor", "invoice_id", "amount_due",
                      "currency", "due_date", "payment_ref")
    }

    return ExtractionResult(
        vendor=data.get("vendor"),
        invoice_id=data.get("invoice_id"),
        amount_due=amount_due,
        currency=data.get("currency"),
        due_date=due_date,
        payment_ref=data.get("payment_ref"),
        confidence=confidence,
    )
