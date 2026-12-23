"""Unified FastAPI + WebSocket API router for Super Logger v11.

Supports:
- Health & supervisor internal WAL-checkpoint IPC
- Owner Master Auth (PBKDF2-SHA256 + optional TOTP 2FA + 15m Step-Up elevation + rate limiting)
- Outbound WSS agent check-in (`/api/v11/fleet/agent-ws`)
- Multiplexed real-time UI WebSocket (`/api/v11/ws`)
- Federated cross-device FTS5 search, enrollment bundle & Cloudflare HTTP/2 tunnel toggle
- Transparent node-scoped proxy endpoints (`/api/v11/nodes/{node_id}/...`)
"""

from __future__ import annotations

import asyncio
import base64
import hmac
import os
import shutil
import time
from typing import Any, Dict, List, Optional

from fastapi import (
    APIRouter,
    BackgroundTasks,
    Depends,
    HTTPException,
    Query,
    Request,
    Response,
    WebSocket,
    WebSocketDisconnect,
)
from fastapi.responses import FileResponse

from core.security import (
    generate_totp_secret,
    hash_password,
    issue_session_token,
    issue_step_up_token,
    verify_password,
    verify_token,
    verify_totp,
)
from supervisor import AdminShellRunner

router = APIRouter()

SESSION_COOKIE = "sl11_session"
STEP_UP_COOKIE = "sl11_step_up"
_LOCAL_HOSTS = frozenset({"127.0.0.1", "::1", "localhost", "testclient"})
_STRIPPED_PUSH_KEYS = frozenset({"node", "auth", "encryption", "secrets"})


def _is_local_request(request: Request) -> bool:
    client = request.client
    return bool(client and client.host in _LOCAL_HOSTS)


def _client_ip(request: Request) -> str:
    forwarded = request.headers.get("CF-Connecting-IP") or request.headers.get("X-Forwarded-For", "")
    if forwarded:
        return forwarded.split(",")[0].strip()
    return request.client.host if request.client else "unknown"


def _extract_session_token(request: Request) -> str:
    tok = request.cookies.get(SESSION_COOKIE, "")
    if tok:
        return tok
    auth_hdr = request.headers.get("Authorization", "")
    if auth_hdr.lower().startswith("bearer "):
        return auth_hdr[7:].strip()
    return ""


def _set_auth_cookies(request: Request, response: Response, session_secret: str, include_step_up: bool = False) -> None:
    is_https = request.url.scheme == "https" or request.headers.get("X-Forwarded-Proto") == "https"
    sess_tok = issue_session_token(session_secret, role="owner", scope="session", ttl_sec=86400 * 7)
    response.set_cookie(
        key=SESSION_COOKIE,
        value=sess_tok,
        httponly=True,
        samesite="strict",
        secure=is_https,
        max_age=86400 * 7,
    )
    if include_step_up:
        step_tok = issue_step_up_token(session_secret, ttl_sec=900)
        response.set_cookie(
            key=STEP_UP_COOKIE,
            value=step_tok,
            httponly=True,
            samesite="strict",
            secure=is_https,
            max_age=900,
        )


def verify_auth(request: Request) -> None:
    cfg = request.app.state.config
    pw_hash = str(cfg.get("auth.password_hash") or "")
    auth_on = bool(cfg.get("auth.auth_enabled", True))
    if _is_local_request(request) and (not pw_hash or not auth_on):
        return
    token = _extract_session_token(request)
    ok, _payload = verify_token(
        str(cfg.get("auth.session_secret") or ""),
        token,
        required_scope="session",
    )
    if not ok:
        raise HTTPException(status_code=401, detail="Authentication required")


def verify_step_up(request: Request) -> None:
    verify_auth(request)
    cfg = request.app.state.config
    pw_hash = str(cfg.get("auth.password_hash") or "")
    if _is_local_request(request) and not pw_hash:
        return
    step_tok = request.cookies.get(STEP_UP_COOKIE, "") or request.headers.get("X-Step-Up-Token", "")
    ok, _payload = verify_token(
        str(cfg.get("auth.session_secret") or ""),
        step_tok,
        required_scope="step_up",
    )
    if not ok:
        raise HTTPException(status_code=403, detail="Step-up Owner verification required")


def _unwrap(res: Dict[str, Any]) -> Dict[str, Any]:
    if not res.get("ok", True) and "code" in res:
        raise HTTPException(status_code=int(res["code"]), detail=res.get("error", "Node error"))
    return res


def _remove_file_safe(path: str) -> None:
    try:
        if path and os.path.exists(path):
            os.remove(path)
    except OSError:
        pass


def _remove_dir_safe(path: str) -> None:
    try:
        if path and os.path.exists(path):
            shutil.rmtree(path, ignore_errors=True)
    except OSError:
        pass


# ---------------------------------------------------------------------------
# Health & Supervisor Internal IPC
# ---------------------------------------------------------------------------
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
        "version": "11.3.0",
        "node_id": cfg.get("node.node_id"),
        "node_name": cfg.get("node.node_name"),
        "role": cfg.get("node.role"),
        "git_commit": ota.get_current_commit() if ota else "",
        "timestamp": time.time(),
    }


@router.post("/internal/prepare_stop")
async def internal_prepare_stop(request: Request):
    sup_tok = request.headers.get("X-Supervisor-Token", "")
    expected = str(getattr(request.app.state, "ipc_token", "") or "")
    authed = bool(expected and sup_tok and hmac.compare_digest(sup_tok, expected))
    if not authed and not _is_local_request(request):
        raise HTTPException(status_code=401, detail="Unauthorized internal IPC call")
    await asyncio.to_thread(request.app.state.storage.checkpoint_wal)
    request.app.state.capture.pause()
    return {"ok": True}


# ---------------------------------------------------------------------------
# Owner Authentication, Setup, TOTP & Step-Up Elevation
# ---------------------------------------------------------------------------
@router.get("/auth/status")
async def auth_status(request: Request):
    cfg = request.app.state.config
    pw_hash = str(cfg.get("auth.password_hash") or "")
    auth_on = bool(cfg.get("auth.auth_enabled", True))
    is_local = _is_local_request(request)
    secret = str(cfg.get("auth.session_secret") or "")

    sess_ok = (is_local and (not pw_hash or not auth_on)) or verify_token(
        secret, _extract_session_token(request), required_scope="session"
    )[0]
    step_ok = (is_local and not pw_hash) or verify_token(
        secret,
        request.cookies.get(STEP_UP_COOKIE, "") or request.headers.get("X-Step-Up-Token", ""),
        required_scope="step_up",
    )[0]

    return {
        "auth_required": bool(pw_hash and auth_on),
        "authenticated": bool(sess_ok),
        "step_up_active": bool(step_ok),
        "has_password": bool(pw_hash),
        "totp_enabled": bool(cfg.get("auth.totp_enabled", False)),
        "username": str(cfg.get("auth.username", "owner")),
        "role": str(cfg.get("node.role", "owner_hub")),
    }


@router.post("/auth/setup_password")
async def auth_setup_password(request: Request, response: Response):
    cfg = request.app.state.config
    has_existing = bool(cfg.get("auth.password_hash"))
    if has_existing:
        verify_auth(request)
    body = await request.json()
    username = str(body.get("username") or "owner").strip() or "owner"
    password = str(body.get("password") or "")
    if len(password) < 6:
        raise HTTPException(status_code=400, detail="Password must be at least 6 characters")

    pw_hash, pw_salt = hash_password(password)
    enable_totp = bool(body.get("enable_totp", False))
    totp_secret = generate_totp_secret() if enable_totp else ""
    cfg.update(
        {
            "auth": {
                "auth_enabled": True,
                "username": username,
                "password_hash": pw_hash,
                "password_salt": pw_salt,
                "totp_enabled": enable_totp,
                "totp_secret": totp_secret,
            }
        }
    )
    _set_auth_cookies(request, response, str(cfg.get("auth.session_secret")), include_step_up=True)
    return {
        "ok": True,
        "username": username,
        "totp_enabled": enable_totp,
        "totp_secret": totp_secret if enable_totp else "",
    }


@router.post("/auth/login")
async def auth_login(request: Request, response: Response):
    cfg = request.app.state.config
    limiter = request.app.state.rate_limiter
    ip = _client_ip(request)
    if not limiter.allow(ip):
        raise HTTPException(status_code=429, detail="Too many failed login attempts. Try again in 60s.")

    body = await request.json()
    username = str(body.get("username") or "").strip()
    password = str(body.get("password") or "")
    totp_code = str(body.get("totp_code") or "")

    expected_user = str(cfg.get("auth.username", "owner"))
    pw_hash = str(cfg.get("auth.password_hash") or "")
    pw_salt = str(cfg.get("auth.password_salt") or "")
    totp_on = bool(cfg.get("auth.totp_enabled", False))
    totp_sec = str(cfg.get("auth.totp_secret") or "")

    ok_user = hmac.compare_digest(username, expected_user)
    ok_pw = verify_password(password, pw_hash, pw_salt)
    ok_totp = (not totp_on) or verify_totp(totp_sec, totp_code)

    if not (ok_user and ok_pw and ok_totp):
        limiter.record_failure(ip)
        raise HTTPException(status_code=401, detail="Invalid credentials or 2FA code")

    limiter.reset(ip)
    _set_auth_cookies(request, response, str(cfg.get("auth.session_secret")), include_step_up=True)
    return {"ok": True, "authenticated": True, "step_up_active": True}


@router.post("/auth/step_up", dependencies=[Depends(verify_auth)])
async def auth_step_up(request: Request, response: Response):
    cfg = request.app.state.config
    body = await request.json()
    password = str(body.get("password") or "")
    totp_code = str(body.get("totp_code") or "")

    pw_hash = str(cfg.get("auth.password_hash") or "")
    pw_salt = str(cfg.get("auth.password_salt") or "")
    if pw_hash:
        if not verify_password(password, pw_hash, pw_salt):
            raise HTTPException(status_code=403, detail="Invalid Owner password")
        if bool(cfg.get("auth.totp_enabled", False)):
            if not verify_totp(str(cfg.get("auth.totp_secret") or ""), totp_code):
                raise HTTPException(status_code=403, detail="Invalid TOTP code")

    _set_auth_cookies(request, response, str(cfg.get("auth.session_secret")), include_step_up=True)
    return {"ok": True, "step_up_active": True}


@router.post("/auth/logout")
async def auth_logout(response: Response):
    response.delete_cookie(SESSION_COOKIE)
    response.delete_cookie(STEP_UP_COOKIE)
    return {"ok": True}


# ---------------------------------------------------------------------------
# WebSockets: Managed Agent Check-In & Real-Time UI Multiplexer
# ---------------------------------------------------------------------------
@router.websocket("/fleet/agent-ws")
async def fleet_agent_ws(websocket: WebSocket):
    await websocket.app.state.hub.handle_agent_websocket(websocket)


@router.websocket("/ws")
async def ui_multiplex_ws(websocket: WebSocket):
    cfg = websocket.app.state.config
    pw_hash = str(cfg.get("auth.password_hash") or "")
    auth_on = bool(cfg.get("auth.auth_enabled", True))
    client_host = websocket.client.host if websocket.client else ""
    is_local = client_host in _LOCAL_HOSTS

    if not (is_local and (not pw_hash or not auth_on)):
        tok = websocket.cookies.get(SESSION_COOKIE, "") or websocket.query_params.get("token", "")
        ok, _ = verify_token(str(cfg.get("auth.session_secret") or ""), tok, required_scope="session")
        if not ok:
            await websocket.close(code=4401)
            return

    await websocket.accept()
    clients = websocket.app.state.ui_ws_clients
    clients.add(websocket)
    try:
        while True:
            msg = await websocket.receive_json()
            mtype = msg.get("type")
            if mtype == "ping":
                await websocket.send_json({"type": "pong", "ts": time.time()})
            elif mtype == "peek_once":
                nid = str(msg.get("node_id") or "local")
                frame = await websocket.app.state.hub.call_node(
                    nid,
                    "peek_frame",
                    {
                        "monitor_id": int(msg.get("monitor_id", 1)),
                        "max_width": int(msg.get("max_width", 1280)),
                        "quality": int(msg.get("quality", 65)),
                        "force_full": bool(msg.get("force_full", False)),
                    },
                    timeout=10.0,
                )
                await websocket.send_json({"type": "peek_frame", "node_id": nid, "frame": frame})
    except WebSocketDisconnect:
        pass
    except Exception:
        pass
    finally:
        clients.discard(websocket)


# ---------------------------------------------------------------------------
# Fleet Hub Orchestration Endpoints
# ---------------------------------------------------------------------------
@router.get("/fleet/nodes", dependencies=[Depends(verify_auth)])
async def fleet_nodes(request: Request):
    hub = request.app.state.hub
    return {
        "ok": True,
        "hub_enabled": hub.is_hub_enabled(),
        "nodes": hub.list_nodes(),
        "tunnel": hub.tunnel.get_status(),
        "relay": hub.relay_client.get_status(),
    }


@router.post("/fleet/enroll", dependencies=[Depends(verify_auth)])
async def fleet_enroll(request: Request):
    hub = request.app.state.hub
    if not hub.is_hub_enabled():
        raise HTTPException(status_code=403, detail="Managed agent cannot generate enrollment tokens")
    body = await request.json() if (await request.body()) else {}
    return hub.generate_enrollment_bundle(str(body.get("public_hub_wss_url") or ""))


@router.get("/fleet/search", dependencies=[Depends(verify_auth)])
async def fleet_search(
    request: Request,
    q: str = Query(""),
    start: Optional[float] = Query(None),
    end: Optional[float] = Query(None),
    per_node_limit: int = Query(15, ge=1, le=50),
):
    return await request.app.state.hub.federated_search(q, start, end, per_node_limit)


@router.post("/fleet/tunnel", dependencies=[Depends(verify_step_up)])
async def fleet_tunnel_control(request: Request):
    hub = request.app.state.hub
    cfg = request.app.state.config
    body = await request.json()
    enable = bool(body.get("enable", False))
    port = int(cfg.get("network.listen_port", 8110))
    if enable:
        ok = await asyncio.to_thread(hub.tunnel.start, port)
        cfg.set("network.cloudflared_enabled", ok)
        return {"ok": ok, "tunnel": hub.tunnel.get_status()}
    await asyncio.to_thread(hub.tunnel.stop)
    cfg.set("network.cloudflared_enabled", False)
    return {"ok": True, "tunnel": hub.tunnel.get_status()}


@router.post("/fleet/push_config", dependencies=[Depends(verify_step_up)])
async def fleet_push_config(request: Request):
    hub = request.app.state.hub
    body = await request.json()
    node_ids: List[str] = list(body.get("node_ids") or [])
    raw_cfg: Dict[str, Any] = dict(body.get("config") or {})
    safe_patch = {k: v for k, v in raw_cfg.items() if k not in _STRIPPED_PUSH_KEYS}
    results = {}
    for nid in node_ids:
        results[nid] = await hub.call_node(nid, "update_config", {"config": safe_patch})
    return {"ok": True, "results": results}


# ---------------------------------------------------------------------------
# Unified Node-Scoped Endpoints (/nodes/{node_id}/...)
# ---------------------------------------------------------------------------
@router.get("/nodes/{node_id}/status", dependencies=[Depends(verify_auth)])
async def node_status(request: Request, node_id: str):
    return _unwrap(await request.app.state.hub.call_node(node_id, "get_status"))


@router.get("/nodes/{node_id}/frames", dependencies=[Depends(verify_auth)])
async def node_frames(
    request: Request,
    node_id: str,
    limit: int = Query(40, ge=1, le=500),
    offset: int = Query(0, ge=0),
    process: Optional[str] = Query(None),
    date: Optional[str] = Query(None),
):
    return _unwrap(
        await request.app.state.hub.call_node(
            node_id,
            "get_frames",
            {"limit": limit, "offset": offset, "process": process, "date": date},
        )
    )


@router.get("/nodes/{node_id}/image/{frame_id}", dependencies=[Depends(verify_auth)])
async def node_image(
    request: Request,
    node_id: str,
    frame_id: int,
    thumb: int = Query(0),
):
    cfg = request.app.state.config
    local_id = str(cfg.get("node.node_id") or "")
    headers = {"Cache-Control": "private, max-age=604800"} if thumb else {}
    if node_id in ("local", local_id):
        raw, mime = await asyncio.to_thread(
            request.app.state.storage.get_frame_image_bytes, frame_id, bool(thumb)
        )
        if not raw:
            raise HTTPException(status_code=404, detail="Frame not found")
        return Response(content=raw, media_type=mime, headers=headers)

    res = _unwrap(
        await request.app.state.hub.call_node(
            node_id, "get_frame_image", {"frame_id": frame_id, "thumb": bool(thumb)}
        )
    )
    if not res.get("ok"):
        raise HTTPException(status_code=404, detail=res.get("error", "Frame not found"))
    raw = base64.b64decode(res["data_b64"])
    return Response(content=raw, media_type=res.get("mime", "image/webp"), headers=headers)


@router.get("/nodes/{node_id}/frames/{frame_id}/ocr-boxes", dependencies=[Depends(verify_auth)])
async def node_ocr_boxes(request: Request, node_id: str, frame_id: int):
    return _unwrap(
        await request.app.state.hub.call_node(node_id, "get_ocr_boxes", {"frame_id": frame_id})
    )


@router.post("/nodes/{node_id}/frames/{frame_id}/redact", dependencies=[Depends(verify_step_up)])
async def node_redact_frame(request: Request, node_id: str, frame_id: int):
    body = await request.json()
    return _unwrap(
        await request.app.state.hub.call_node(
            node_id, "redact_frame", {"frame_id": frame_id, **body}
        )
    )


@router.get("/nodes/{node_id}/timeline", dependencies=[Depends(verify_auth)])
async def node_timeline(
    request: Request,
    node_id: str,
    hours: int = Query(24, ge=1, le=720),
    date: Optional[str] = Query(None),
):
    return _unwrap(
        await request.app.state.hub.call_node(
            node_id, "get_timeline", {"hours": hours, "date": date}
        )
    )


@router.get("/nodes/{node_id}/summary", dependencies=[Depends(verify_auth)])
async def node_summary(request: Request, node_id: str, days: int = Query(7, ge=1, le=365)):
    return _unwrap(await request.app.state.hub.call_node(node_id, "get_summary", {"days": days}))


@router.get("/nodes/{node_id}/search", dependencies=[Depends(verify_auth)])
async def node_search(
    request: Request,
    node_id: str,
    q: str = Query(""),
    mode: str = Query("frames"),
    start: Optional[float] = Query(None),
    end: Optional[float] = Query(None),
    process: Optional[str] = Query(None),
    page: int = Query(1, ge=1),
    per_page: int = Query(20, ge=1, le=100),
):
    action = "search_keystrokes" if mode == "keystrokes" else "search_frames"
    return _unwrap(
        await request.app.state.hub.call_node(
            node_id,
            action,
            {"q": q, "start": start, "end": end, "process": process, "page": page, "per_page": per_page},
        )
    )


@router.get("/nodes/{node_id}/heatmaps/keyboard", dependencies=[Depends(verify_auth)])
async def node_kb_heatmap(
    request: Request,
    node_id: str,
    start: Optional[float] = Query(None),
    end: Optional[float] = Query(None),
):
    return _unwrap(
        await request.app.state.hub.call_node(node_id, "get_keyboard_heatmap", {"start": start, "end": end})
    )


@router.get("/nodes/{node_id}/heatmaps/mouse", dependencies=[Depends(verify_auth)])
async def node_mouse_heatmap(
    request: Request,
    node_id: str,
    start: Optional[float] = Query(None),
    end: Optional[float] = Query(None),
    monitor_id: Optional[int] = Query(None),
):
    return _unwrap(
        await request.app.state.hub.call_node(
            node_id,
            "get_mouse_heatmap",
            {"start": start, "end": end, "monitor_id": monitor_id},
        )
    )


@router.get("/nodes/{node_id}/dvr/overlay", dependencies=[Depends(verify_auth)])
async def node_dvr_overlay(
    request: Request,
    node_id: str,
    start: float = Query(...),
    end: float = Query(...),
    monitor_id: Optional[int] = Query(None),
):
    return _unwrap(
        await request.app.state.hub.call_node(
            node_id, "get_dvr_overlay", {"start": start, "end": end, "monitor_id": monitor_id}
        )
    )


@router.get("/nodes/{node_id}/dvr/buckets", dependencies=[Depends(verify_auth)])
async def node_dvr_buckets(
    request: Request,
    node_id: str,
    start: float = Query(...),
    end: float = Query(...),
):
    return _unwrap(
        await request.app.state.hub.call_node(node_id, "get_activity_buckets", {"start": start, "end": end})
    )


@router.get("/nodes/{node_id}/metrics", dependencies=[Depends(verify_auth)])
async def node_metrics(request: Request, node_id: str, limit: int = Query(120, ge=1, le=1440)):
    return _unwrap(
        await request.app.state.hub.call_node(node_id, "get_system_metrics", {"limit": limit})
    )


@router.post("/nodes/{node_id}/capture/{op}", dependencies=[Depends(verify_auth)])
async def node_capture_control(request: Request, node_id: str, op: str):
    raw = await request.body()
    body = await request.json() if raw else {}
    return _unwrap(await request.app.state.hub.call_node(node_id, "capture_control", {"op": op, **body}))


@router.get("/nodes/{node_id}/peek", dependencies=[Depends(verify_auth)])
async def node_peek(
    request: Request,
    node_id: str,
    monitor_id: int = Query(1),
    max_width: int = Query(1280),
    quality: int = Query(65),
    force_full: int = Query(0),
):
    return _unwrap(
        await request.app.state.hub.call_node(
            node_id,
            "peek_frame",
            {
                "monitor_id": monitor_id,
                "max_width": max_width,
                "quality": quality,
                "force_full": bool(force_full),
            },
        )
    )


@router.post("/nodes/{node_id}/kvm/input", dependencies=[Depends(verify_step_up)])
async def node_kvm_input(request: Request, node_id: str):
    body = await request.json()
    return _unwrap(
        await request.app.state.hub.call_node(
            node_id, "kvm_input", {"event": body, "dry_run": bool(body.get("dry_run", False))}
        )
    )


@router.get("/nodes/{node_id}/processes", dependencies=[Depends(verify_auth)])
async def node_processes(
    request: Request,
    node_id: str,
    limit: int = Query(60, ge=1, le=200),
    sort_by: str = Query("cpu"),
):
    return _unwrap(
        await request.app.state.hub.call_node(
            node_id, "list_processes", {"limit": limit, "sort_by": sort_by}
        )
    )


@router.post("/nodes/{node_id}/processes/{pid}/kill", dependencies=[Depends(verify_step_up)])
async def node_kill_process(request: Request, node_id: str, pid: int):
    return _unwrap(await request.app.state.hub.call_node(node_id, "kill_process", {"pid": pid}))


@router.post("/nodes/{node_id}/power/{power_action}", dependencies=[Depends(verify_step_up)])
async def node_power_action(request: Request, node_id: str, power_action: str):
    raw = await request.body()
    body = await request.json() if raw else {}
    return _unwrap(
        await request.app.state.hub.call_node(
            node_id,
            "power_action",
            {"power_action": power_action, "dry_run": bool(body.get("dry_run", False))},
        )
    )


@router.get("/nodes/{node_id}/shell/quick_actions", dependencies=[Depends(verify_auth)])
async def node_shell_quick_actions(node_id: str):
    return {"ok": True, "node_id": node_id, "actions": AdminShellRunner.QUICK_ACTIONS}


@router.post("/nodes/{node_id}/shell/exec", dependencies=[Depends(verify_step_up)])
async def node_shell_exec(request: Request, node_id: str):
    body = await request.json()
    timeout = float(body.get("timeout_sec", 120)) + 5.0
    return _unwrap(
        await request.app.state.hub.call_node(node_id, "remote_shell", body, timeout=timeout)
    )


@router.get("/nodes/{node_id}/git/history", dependencies=[Depends(verify_auth)])
async def node_git_history(request: Request, node_id: str, limit: int = Query(15, ge=1, le=50)):
    return _unwrap(
        await request.app.state.hub.call_node(node_id, "git_history", {"limit": limit})
    )


@router.post("/nodes/{node_id}/ota/apply", dependencies=[Depends(verify_step_up)])
async def node_ota_apply(request: Request, node_id: str):
    body = await request.json()
    return _unwrap(
        await request.app.state.hub.call_node(node_id, "ota_apply", body, timeout=90.0)
    )


@router.post("/nodes/{node_id}/files/upload", dependencies=[Depends(verify_step_up)])
async def node_file_upload(request: Request, node_id: str):
    body = await request.json()
    return _unwrap(await request.app.state.hub.call_node(node_id, "file_upload", body, timeout=60.0))


@router.get("/nodes/{node_id}/files/download", dependencies=[Depends(verify_step_up)])
async def node_file_download(request: Request, node_id: str, path: str = Query(...)):
    return _unwrap(
        await request.app.state.hub.call_node(node_id, "file_download", {"path": path}, timeout=60.0)
    )


@router.get("/nodes/{node_id}/config", dependencies=[Depends(verify_auth)])
async def node_get_config(request: Request, node_id: str):
    return _unwrap(await request.app.state.hub.call_node(node_id, "get_config"))


@router.post("/nodes/{node_id}/config", dependencies=[Depends(verify_step_up)])
async def node_update_config(request: Request, node_id: str):
    body = await request.json()
    return _unwrap(
        await request.app.state.hub.call_node(node_id, "update_config", {"config": body})
    )


@router.post("/nodes/{node_id}/quota/enforce", dependencies=[Depends(verify_step_up)])
async def node_enforce_quota(request: Request, node_id: str):
    cfg = request.app.state.config
    if node_id not in ("local", str(cfg.get("node.node_id") or "")):
        raise HTTPException(status_code=400, detail="Remote manual quota enforcement not yet wired")
    stats = await asyncio.to_thread(request.app.state.quota.enforce_quota_now)
    return {"ok": True, **stats}


@router.get("/nodes/local/export/video", dependencies=[Depends(verify_auth)])
async def local_export_video(
    request: Request,
    background_tasks: BackgroundTasks,
    start: float = Query(...),
    end: float = Query(...),
    fps: int = Query(10, ge=1, le=60),
):
    mp4_path, err = await asyncio.to_thread(request.app.state.storage.export_video_mp4, start, end, fps)
    if not mp4_path:
        raise HTTPException(status_code=404 if "No " in err else 500, detail=err)
    background_tasks.add_task(_remove_file_safe, mp4_path)
    return FileResponse(path=mp4_path, media_type="video/mp4", filename=f"sl11_replay_{int(start)}_{int(end)}.mp4")


@router.get("/nodes/local/export/zip", dependencies=[Depends(verify_auth)])
async def local_export_zip(
    request: Request,
    background_tasks: BackgroundTasks,
    start_date: str = Query(...),
    end_date: str = Query(...),
    include_db: bool = Query(True),
):
    zip_path, tmp_dir, err = await asyncio.to_thread(
        request.app.state.storage.export_backup_zip, start_date, end_date, include_db
    )
    if not zip_path:
        raise HTTPException(status_code=404 if "No data" in err else 400, detail=err)
    if tmp_dir:
        background_tasks.add_task(_remove_dir_safe, tmp_dir)
    return FileResponse(
        path=zip_path,
        media_type="application/zip",
        filename=f"sl11_backup_{start_date}_to_{end_date}.zip",
    )
