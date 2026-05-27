"""
tracer.py
=========
Langfuse client singleton and helpers for Pay Me On Time.

Configured for Langfuse Cloud (production).  All keys come from env vars —
never hardcoded.  A single Langfuse instance is reused across the process.

Env vars required (set in .env or .env.production):
  LANGFUSE_PUBLIC_KEY  – project public key from Langfuse Cloud settings
  LANGFUSE_SECRET_KEY  – project secret key
  LANGFUSE_HOST        – defaults to https://cloud.langfuse.com (production)

Optional:
  LANGFUSE_RELEASE     – git SHA or release tag; shows in Langfuse UI
  LANGFUSE_ENVIRONMENT – "production" | "staging" | "development"
  LANGFUSE_DEBUG       – "true" to print trace data to stdout (local dev only)
"""

from __future__ import annotations

import os
from functools import lru_cache

from langfuse import Langfuse


@lru_cache(maxsize=1)
def get_langfuse() -> Langfuse:
    """Return a cached Langfuse client pointed at production Cloud."""
    return Langfuse(
        public_key=os.environ["LANGFUSE_PUBLIC_KEY"],
        secret_key=os.environ["LANGFUSE_SECRET_KEY"],
        host=os.environ.get("LANGFUSE_HOST", "https://cloud.langfuse.com"),
        release=os.environ.get("LANGFUSE_RELEASE"),
        debug=os.environ.get("LANGFUSE_DEBUG", "false").lower() == "true",
    )


def flush() -> None:
    """Flush all pending events — call at the end of a request or job."""
    get_langfuse().flush()
