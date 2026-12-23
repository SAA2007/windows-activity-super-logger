"""Minimal loopback-only API for Super Logger v11 Linux Managed Agent.

Enforces strict Owner-only hub separation:
- NO web dashboard / SPA UI
- NO fleet hub routes, login endpoints, or enrollment endpoints
- ONLY `/api/v11/health` (for local supervisor watchdog) and
  supervisor-token-protected `/api/v11/internal/prepare_stop` (for atomic OTA WAL checkpoint).
"""

from __future__ import annotations

import asyncio
import hmac
import time

from fastapi import APIRouter, HTTPException, Request

from core.platform_linux import detect_session_backend

router = APIRouter()


@router.get("/health")
async def health_check(request: Request):
    cfg = request.app.state.config
    storage = request.app.state.storage
    ota = request.app.state.ota
    db_ok = False
    try:
        with storage._get_conn() as conn:
            conn.execute("SELECT 1").fetchone()
        db_ok = True
    except Exception:
        db_ok = False
    return {
        "healthy": db_ok,
        "version": "11.2.0-linux",
        "os": "linux",
        "session_type": detect_session_backend(),
        "node_id": cfg.get("node.node_id"),
        "node_name": cfg.get("node.node_name"),
        "role": "managed_agent",
        "expose_local_ui": False,
        "git_commit": ota.get_current_commit() if ota else "",
        "ota_status": ota.read_state().get("status", "idle") if ota else "unknown",
        "timestamp": time.time(),
    }


@router.post("/internal/prepare_stop")
async def internal_prepare_stop(request: Request):
    sup_tok = request.headers.get("X-Supervisor-Token", "")
    expected = str(getattr(request.app.state, "ipc_token", "") or "")
    if not (expected and sup_tok and hmac.compare_digest(sup_tok, expected)):
        raise HTTPException(status_code=401, detail="Unauthorized internal IPC call")
    await asyncio.to_thread(request.app.state.storage.checkpoint_wal)
    request.app.state.capture.pause()
    return {"ok": True}
