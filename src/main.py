"""
main.py
=======
FastAPI application entry point.

Routes wired here:
  POST /webhook/gmail          ← Gmail Pub/Sub push
  GET  /auth/google/callback   ← OAuth redirect
  GET  /approval/{token}       ← HITL approve/reject callback
  GET  /healthz                ← health check
"""

from __future__ import annotations

from fastapi import FastAPI

app = FastAPI(title="Pay Me On Time", version="0.1.0")


@app.get("/healthz")
async def health() -> dict:
    return {"status": "ok"}


# ── Webhook / trigger ────────────────────────────────────────────────────────
# Uncomment as each module is implemented:

# from trigger.webhook_receiver import router as webhook_router
# app.include_router(webhook_router, prefix="/webhook")

# ── OAuth ────────────────────────────────────────────────────────────────────
# from auth.google import router as auth_router
# app.include_router(auth_router, prefix="/auth")

# ── HITL approval callback ───────────────────────────────────────────────────
# from notifications.callback_router import router as hitl_router
# app.include_router(hitl_router, prefix="/approval")
