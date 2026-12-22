import asyncio
import hashlib
import hmac
import logging
import os
import shutil
from typing import Any, Dict, Optional

from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException, Query, Request, Response
from fastapi.responses import FileResponse
from core.config import get_lan_ips

logger = logging.getLogger(__name__)
router = APIRouter()

SESSION_COOKIE = "sl10_session"


def _compute_session_token(config) -> str:
    user = str(config.get("webui_username", "admin"))
    pw = str(config.get("webui_password", "admin"))
    secret = str(config.get("encryption_key", "sl10-default-secret"))
    msg = f"{user}:{pw}".encode("utf-8")
    return hmac.new(secret.encode("utf-8"), msg, hashlib.sha256).hexdigest()


def verify_auth(request: Request) -> None:
    config = request.app.state.config
    if not config.get("auth_enabled", False):
        return
    token = request.cookies.get(SESSION_COOKIE, "")
    expected = _compute_session_token(config)
    if not token or not hmac.compare_digest(token, expected):
        raise HTTPException(status_code=401, detail="Authentication required")


# -------------------------------------------------------------------------
# Authentication Endpoints
# -------------------------------------------------------------------------
@router.get("/auth/status")
async def auth_status(request: Request):
    config = request.app.state.config
    auth_enabled = bool(config.get("auth_enabled", False))
    if not auth_enabled:
        return {"auth_enabled": False, "authenticated": True}
    token = request.cookies.get(SESSION_COOKIE, "")
    expected = _compute_session_token(config)
    is_authed = bool(token and hmac.compare_digest(token, expected))
    return {"auth_enabled": True, "authenticated": is_authed}


@router.post("/auth/login")
async def auth_login(request: Request, response: Response):
    config = request.app.state.config
    body = await request.json()
    username = str(body.get("username", "")).strip()
    password = str(body.get("password", ""))

    expected_user = str(config.get("webui_username", "admin"))
    expected_pass = str(config.get("webui_password", "admin"))

    if username == expected_user and password == expected_pass:
        token = _compute_session_token(config)
        response.set_cookie(
            key=SESSION_COOKIE,
            value=token,
            httponly=True,
            samesite="lax",
            max_age=86400 * 7,
        )
        return {"success": True, "authenticated": True}
    raise HTTPException(status_code=401, detail="Invalid username or password")


@router.post("/auth/logout")
async def auth_logout(response: Response):
    response.delete_cookie(SESSION_COOKIE)
    return {"success": True}


# -------------------------------------------------------------------------
# System Status & Controls
# -------------------------------------------------------------------------
@router.get("/status", dependencies=[Depends(verify_auth)])
async def get_system_status(request: Request):
    capture = request.app.state.capture
    ocr = request.app.state.ocr
    storage = request.app.state.storage
    config = request.app.state.config

    cap_status = await asyncio.to_thread(capture.get_status)
    ocr_status = await asyncio.to_thread(ocr.get_status)
    port = int(config.get("webui_port", 8000))
    lan_ips = await asyncio.to_thread(get_lan_ips)
    network_urls = [f"http://{ip}:{port}" for ip in lan_ips]

    return {
        "version": "10.0",
        "capture": cap_status,
        "ocr": ocr_status,
        "encryption_enabled": bool(config.get("encryption_enabled", False)),
        "base_folder": str(storage.base_folder),
        "local_url": f"http://127.0.0.1:{port}",
        "network_urls": network_urls,
        "webui_host": config.get("webui_host", "0.0.0.0"),
        "webui_port": port,
    }


@router.post("/control/pause", dependencies=[Depends(verify_auth)])
async def control_pause(request: Request):
    request.app.state.capture.pause()
    return {"success": True, "paused": True}


@router.post("/control/resume", dependencies=[Depends(verify_auth)])
async def control_resume(request: Request):
    request.app.state.capture.resume()
    return {"success": True, "paused": False}


@router.post("/control/suspend", dependencies=[Depends(verify_auth)])
async def control_suspend(request: Request):
    body = await request.json()
    minutes = int(body.get("minutes", 10))
    request.app.state.capture.suspend(minutes * 60)
    return {"success": True, "suspended_minutes": minutes}


@router.post("/control/capture_now", dependencies=[Depends(verify_auth)])
async def control_capture_now(request: Request):
    capture = request.app.state.capture
    event = await capture.capture_once(wait=True)
    if event is None:
        raise HTTPException(
            status_code=503,
            detail="Screen capture unavailable (workstation may be locked or on UAC screen).",
        )
    return {
        "success": True,
        "timestamp": event["timestamp"],
        "title": event["title"],
        "process_name": event["process_name"],
    }


@router.post("/control/shutdown", dependencies=[Depends(verify_auth)])
async def control_shutdown(request: Request):
    logger.info("Graceful shutdown requested via Web UI.")
    capture = request.app.state.capture
    ocr = request.app.state.ocr
    storage = request.app.state.storage

    await capture.stop()
    await ocr.stop()
    await storage.stop()

    async def _delayed_exit():
        await asyncio.sleep(0.4)
        os._exit(0)

    asyncio.create_task(_delayed_exit())
    return {"success": True, "message": "Super Logger v10 is shutting down."}


# -------------------------------------------------------------------------
# Activity Logs & Images
# -------------------------------------------------------------------------
@router.get("/logs", dependencies=[Depends(verify_auth)])
async def get_logs(
    request: Request,
    limit: int = Query(50, ge=1, le=500),
    offset: int = Query(0, ge=0),
    process: Optional[str] = Query(None),
    date: Optional[str] = Query(None),
):
    storage = request.app.state.storage
    return await asyncio.to_thread(storage.get_logs, limit, offset, process, date)


@router.get("/image/{screenshot_id}", dependencies=[Depends(verify_auth)])
async def get_image_by_id(request: Request, screenshot_id: int):
    storage = request.app.state.storage
    img_bytes = await asyncio.to_thread(storage.get_image_bytes_by_id, screenshot_id)
    if not img_bytes:
        raise HTTPException(status_code=404, detail="Screenshot not found or decryption failed")
    return Response(content=img_bytes, media_type="image/png")


@router.get("/image", dependencies=[Depends(verify_auth)])
async def get_image_by_path(request: Request, path: str = Query(...)):
    storage = request.app.state.storage
    img_bytes = await asyncio.to_thread(storage.get_image_bytes_by_path, path)
    if not img_bytes:
        raise HTTPException(status_code=404, detail="Screenshot not found")
    return Response(content=img_bytes, media_type="image/png")


# -------------------------------------------------------------------------
# Timeline & Replay Viewer
# -------------------------------------------------------------------------
@router.get("/timeline", dependencies=[Depends(verify_auth)])
async def get_timeline(
    request: Request,
    hours: int = Query(24, ge=1, le=720),
    date: Optional[str] = Query(None),
):
    storage = request.app.state.storage
    blocks = await asyncio.to_thread(storage.get_timeline, hours, date)
    return {"timeline": blocks}


@router.get("/screenshots", dependencies=[Depends(verify_auth)])
async def get_screenshots(
    request: Request,
    start: Optional[float] = Query(None),
    end: Optional[float] = Query(None),
    limit: int = Query(500, ge=1, le=2000),
):
    storage = request.app.state.storage
    items = await asyncio.to_thread(storage.get_screenshots_range, start, end, limit)
    return {"screenshots": items, "count": len(items)}


# -------------------------------------------------------------------------
# OCR & Full-Text Search
# -------------------------------------------------------------------------
@router.get("/search", dependencies=[Depends(verify_auth)])
async def search_logs(
    request: Request,
    q: str = Query(""),
    start: Optional[float] = Query(None),
    end: Optional[float] = Query(None),
    page: int = Query(1, ge=1),
    per_page: int = Query(20, ge=1, le=100),
):
    storage = request.app.state.storage
    return await asyncio.to_thread(storage.search, q, start, end, page, per_page)


@router.get("/ocr/status", dependencies=[Depends(verify_auth)])
async def get_ocr_status(request: Request):
    ocr = request.app.state.ocr
    return await asyncio.to_thread(ocr.get_status)


@router.post("/ocr/index", dependencies=[Depends(verify_auth)])
async def start_ocr_indexing(request: Request):
    ocr = request.app.state.ocr
    return await ocr.start_indexing()


@router.post("/ocr/stop", dependencies=[Depends(verify_auth)])
async def stop_ocr_indexing(request: Request):
    ocr = request.app.state.ocr
    return await ocr.stop_indexing()


@router.post("/ocr/install", dependencies=[Depends(verify_auth)])
async def install_tesseract_endpoint(request: Request):
    ocr = request.app.state.ocr
    return await ocr.install_tesseract()


@router.post("/ocr/config", dependencies=[Depends(verify_auth)])
async def update_ocr_config(request: Request):
    config = request.app.state.config
    ocr = request.app.state.ocr
    body = await request.json()
    updates = {}
    if "realtime" in body:
        updates["ocr_realtime"] = bool(body["realtime"])
    if "enable_ocr" in body:
        updates["enable_ocr"] = bool(body["enable_ocr"])
    if "tesseract_cmd" in body:
        updates["tesseract_cmd"] = str(body["tesseract_cmd"]).strip()
    if updates:
        config.update(updates)
        ocr._setup_tesseract()
    return await asyncio.to_thread(ocr.get_status)


# -------------------------------------------------------------------------
# Summary & Analytics
# -------------------------------------------------------------------------
@router.get("/summary", dependencies=[Depends(verify_auth)])
async def get_summary(request: Request, days: int = Query(7, ge=1, le=365)):
    storage = request.app.state.storage
    return await asyncio.to_thread(storage.get_summary, days)


# -------------------------------------------------------------------------
# Video & ZIP Export + Retention Cleanup
# -------------------------------------------------------------------------
def _remove_file_safe(path: str) -> None:
    try:
        if path and os.path.exists(path):
            os.remove(path)
    except Exception as e:
        logger.debug(f"Temp file cleanup error ({path}): {e}")


def _remove_dir_safe(path: str) -> None:
    try:
        if path and os.path.exists(path):
            shutil.rmtree(path, ignore_errors=True)
    except Exception as e:
        logger.debug(f"Temp dir cleanup error ({path}): {e}")


@router.get("/export/video", dependencies=[Depends(verify_auth)])
async def export_video(
    request: Request,
    background_tasks: BackgroundTasks,
    start: float = Query(...),
    end: float = Query(...),
    fps: int = Query(10, ge=1, le=60),
):
    storage = request.app.state.storage
    mp4_path, err = await asyncio.to_thread(storage.export_video_mp4, start, end, fps)
    if not mp4_path:
        raise HTTPException(status_code=404 if "No " in err else 500, detail=err)

    background_tasks.add_task(_remove_file_safe, mp4_path)
    return FileResponse(
        path=mp4_path,
        media_type="video/mp4",
        filename=f"replay_{int(start)}_{int(end)}.mp4",
    )


@router.get("/export/zip", dependencies=[Depends(verify_auth)])
async def export_zip(
    request: Request,
    background_tasks: BackgroundTasks,
    start_date: str = Query(...),
    end_date: str = Query(...),
    include_db: bool = Query(True),
):
    storage = request.app.state.storage
    zip_path, tmp_dir, err = await asyncio.to_thread(
        storage.export_backup_zip, start_date, end_date, include_db
    )
    if not zip_path:
        raise HTTPException(status_code=404 if "No data" in err else 400, detail=err)

    if tmp_dir:
        background_tasks.add_task(_remove_dir_safe, tmp_dir)
    return FileResponse(
        path=zip_path,
        media_type="application/zip",
        filename=f"superlogger_backup_{start_date}_to_{end_date}.zip",
    )


@router.post("/export/cleanup", dependencies=[Depends(verify_auth)])
async def run_retention_cleanup(request: Request):
    storage = request.app.state.storage
    body = await request.json()
    days = body.get("retention_days")
    days_int = int(days) if days is not None else None
    result = await asyncio.to_thread(storage.cleanup_old_data, days_int)
    return {"success": True, **result}


# -------------------------------------------------------------------------
# Configuration Management
# -------------------------------------------------------------------------
CONFIG_DESCRIPTIONS: Dict[str, str] = {
    "base_folder": "Directory where screenshots and logger.db are stored.",
    "capture_interval_sec": "Seconds between automatic screenshots.",
    "min_free_space_gb": "Minimum free disk space (GB) before capture auto-pauses.",
    "retention_days": "Automatically delete data older than this many days (0 = keep forever).",
    "draw_timestamp": "Draw a timestamp badge on the top-left of captured screenshots.",
    "enable_ocr": "Enable Tesseract OCR integration.",
    "ocr_realtime": "Extract text immediately on every screenshot ('OCR As You Go').",
    "auto_install_tesseract": "Automatically download and install Tesseract-OCR if missing.",
    "ocr_workers": "Worker threads for OCR indexing.",
    "tesseract_cmd": "Optional custom path to tesseract.exe (auto-detected if blank).",
    "encryption_enabled": "Encrypt new screenshots (.enc) and DB fields using AES-256-CBC.",
    "encryption_password": "Optional password to derive AES-256 key via PBKDF2 (uses persisted random key if blank).",
    "encryption_key": "Persisted Base64 256-bit key (auto-generated and saved on first run).",
    "auth_enabled": "Require username/password login to access the Web Dashboard.",
    "webui_username": "Login username when authentication is enabled.",
    "webui_password": "Login password when authentication is enabled.",
    "webui_host": "Bind address for the Web UI server (restart required).",
    "webui_port": "Port for the Web UI server (restart required).",
}


@router.get("/config", dependencies=[Depends(verify_auth)])
async def get_config(request: Request):
    config = request.app.state.config
    return {
        "config": config.to_dict(mask_secrets=False),
        "descriptions": CONFIG_DESCRIPTIONS,
    }


@router.post("/config", dependencies=[Depends(verify_auth)])
async def update_config(request: Request):
    config = request.app.state.config
    storage = request.app.state.storage
    ocr = request.app.state.ocr

    body = await request.json()
    updated = config.update(body)
    await asyncio.to_thread(storage.reload_config)
    ocr._setup_tesseract()

    return {
        "success": True,
        "config": updated,
    }


@router.post("/config/browse_folder", dependencies=[Depends(verify_auth)])
async def browse_folder(request: Request):
    config = request.app.state.config
    storage = request.app.state.storage

    def _open_dialog() -> str:
        try:
            import tkinter as tk
            from tkinter import filedialog

            root = tk.Tk()
            root.withdraw()
            root.attributes("-topmost", True)
            selected = filedialog.askdirectory(
                initialdir=config.get("base_folder", ""),
                title="Select Storage Folder for Super Logger v10",
            )
            root.destroy()
            return selected or ""
        except Exception as e:
            logger.error(f"Folder browser dialog failed: {e}")
            return ""

    chosen = await asyncio.to_thread(_open_dialog)
    if chosen:
        resolved = str(os.path.abspath(chosen))
        config.set("base_folder", resolved)
        await asyncio.to_thread(storage.reload_config)
        return {"success": True, "base_folder": resolved}
    return {"success": False, "base_folder": config.get("base_folder")}
