"""Outbound WSS/WS Fleet Agent client (wsproto RFC-6455, zero extra pip deps)
and shared NodeCommandDispatcher enforcing asymmetric Ed25519 signature verification.
"""

from __future__ import annotations

import asyncio
import base64
import hashlib
import hmac
import json
import logging
import os
import ssl
import time
import urllib.request
from pathlib import Path
from typing import Any, Callable, Dict, Optional
from urllib.parse import urlsplit

import wsproto
from wsproto import ConnectionType
from wsproto.events import (
    AcceptConnection,
    BytesMessage,
    CloseConnection,
    Message,
    Ping,
    Pong,
    RejectConnection,
    Request,
    TextMessage,
)

from core.security import CommandVerifier

logger = logging.getLogger(__name__)

PRIVILEGED_ACTIONS = frozenset(
    {
        "remote_shell",
        "kvm_input",
        "power_action",
        "kill_process",
        "capture_control",
        "update_config",
        "ota_apply",
        "file_upload",
        "file_download",
        "redact_frame",
    }
)


def canonical_json_bytes(obj: Any) -> bytes:
    return json.dumps(obj if obj is not None else {}, sort_keys=True, separators=(",", ":")).encode("utf-8")


def compute_agent_handshake_proof(enrollment_token: str, node_id: str, ts: float) -> str:
    msg = f"{node_id}:{int(ts)}".encode("utf-8")
    return hmac.new(enrollment_token.encode("utf-8"), msg, hashlib.sha256).hexdigest()


class AsyncWSProtoClient:
    """Minimal RFC-6455 WebSocket client over asyncio TCP/TLS using wsproto."""

    def __init__(self, url: str, headers: Optional[Dict[str, str]] = None):
        self.url = url
        self.headers = headers or {}
        self._reader: Optional[asyncio.StreamReader] = None
        self._writer: Optional[asyncio.StreamWriter] = None
        self._ws: Optional[wsproto.WSConnection] = None
        self._text_buf: list[str] = []
        self._closed = False

    async def connect(self, timeout: float = 10.0) -> None:
        parsed = urlsplit(self.url)
        is_tls = parsed.scheme.lower() == "wss"
        host = parsed.hostname or "127.0.0.1"
        port = parsed.port or (443 if is_tls else 80)
        target = parsed.path or "/"
        if parsed.query:
            target = f"{target}?{parsed.query}"
        host_header = host if parsed.port in (None, 443 if is_tls else 80) else f"{host}:{port}"

        ssl_ctx = ssl.create_default_context() if is_tls else None
        self._reader, self._writer = await asyncio.wait_for(
            asyncio.open_connection(
                host,
                port,
                ssl=ssl_ctx,
                server_hostname=host if is_tls else None,
            ),
            timeout=timeout,
        )
        self._ws = wsproto.WSConnection(ConnectionType.CLIENT)
        extra_headers = [(k.encode("ascii"), v.encode("ascii")) for k, v in self.headers.items()]
        req = Request(host=host_header, target=target, extra_headers=extra_headers)
        self._writer.write(self._ws.send(req))
        await self._writer.drain()

        while True:
            chunk = await asyncio.wait_for(self._reader.read(65536), timeout=timeout)
            if not chunk:
                raise ConnectionError("Server closed connection during WS handshake")
            self._ws.receive_data(chunk)
            for ev in self._ws.events():
                if isinstance(ev, AcceptConnection):
                    return
                if isinstance(ev, RejectConnection):
                    raise ConnectionError(f"WS handshake rejected (HTTP {ev.status_code})")

    async def send_json(self, obj: Dict[str, Any]) -> None:
        if self._closed or self._ws is None or self._writer is None:
            raise ConnectionError("WebSocket is closed")
        data = json.dumps(obj, separators=(",", ":"))
        self._writer.write(self._ws.send(Message(data=data)))
        await self._writer.drain()

    async def recv_json(self, timeout: Optional[float] = None) -> Optional[Dict[str, Any]]:
        if self._closed or self._ws is None or self._reader is None or self._writer is None:
            return None
        while True:
            for ev in self._ws.events():
                if isinstance(ev, Ping):
                    self._writer.write(self._ws.send(ev.response()))
                    await self._writer.drain()
                elif isinstance(ev, Pong):
                    continue
                elif isinstance(ev, TextMessage):
                    self._text_buf.append(ev.data)
                    if ev.message_finished:
                        full = "".join(self._text_buf)
                        self._text_buf.clear()
                        return json.loads(full)
                elif isinstance(ev, BytesMessage):
                    if ev.message_finished:
                        try:
                            return json.loads(ev.data.decode("utf-8"))
                        except Exception:
                            continue
                elif isinstance(ev, CloseConnection):
                    self._closed = True
                    return None

            read_coro = self._reader.read(65536)
            chunk = await asyncio.wait_for(read_coro, timeout=timeout) if timeout else await read_coro
            if not chunk:
                self._closed = True
                return None
            self._ws.receive_data(chunk)

    async def close(self) -> None:
        if self._closed:
            return
        self._closed = True
        if self._ws is not None and self._writer is not None:
            try:
                self._writer.write(self._ws.send(CloseConnection(code=1000)))
                await self._writer.drain()
            except Exception:
                pass
        if self._writer is not None:
            try:
                self._writer.close()
                await self._writer.wait_closed()
            except Exception:
                pass


class NodeCommandDispatcher:
    """Executes local or Hub-proxied RPC actions with Ed25519 verification on managed nodes."""

    def __init__(
        self,
        config,
        storage,
        capture=None,
        telemetry=None,
        ocr=None,
        quota=None,
        kvm=None,
        shell_runner=None,
        ota_engine=None,
        require_signature: Optional[bool] = None,
    ):
        self.config = config
        self.storage = storage
        self.capture = capture
        self.telemetry = telemetry
        self.ocr = ocr
        self.quota = quota
        self.kvm = kvm
        self.shell_runner = shell_runner
        self.ota_engine = ota_engine
        self._require_signature_override = require_signature

    @property
    def require_signature(self) -> bool:
        if self._require_signature_override is not None:
            return self._require_signature_override
        return self.config.get("node.role") == "managed_agent"

    def _verify_envelope(
        self, action: str, params: Dict[str, Any], envelope: Optional[Dict[str, Any]]
    ) -> tuple[bool, str]:
        if not self.require_signature or action not in PRIVILEGED_ACTIONS:
            return True, "ok"
        if not envelope:
            return False, "Missing Ed25519 owner signature envelope"
        pub_b64 = str(self.config.get("auth.owner_public_key_b64") or "")
        verifier = getattr(self, "_verifier", None)
        if verifier is None or verifier.owner_pub_b64 != pub_b64:
            verifier = CommandVerifier(pub_b64)
            self._verifier = verifier
        node_id = str(self.config.get("node.node_id") or "")
        return verifier.verify(envelope, expected_node_id=node_id, body=canonical_json_bytes(params))

    async def dispatch(
        self,
        action: str,
        params: Optional[Dict[str, Any]] = None,
        envelope: Optional[Dict[str, Any]] = None,
        on_shell_chunk: Optional[Callable[[str, str], None]] = None,
    ) -> Dict[str, Any]:
        p = params or {}
        ok_sig, reason = self._verify_envelope(action, p, envelope)
        if not ok_sig:
            return {"ok": False, "code": 403, "error": f"Signature rejected: {reason}"}

        try:
            # --- Read-Only Queries ---
            if action == "get_status":
                return {
                    "ok": True,
                    "node_id": self.config.get("node.node_id"),
                    "node_name": self.config.get("node.node_name"),
                    "role": self.config.get("node.role"),
                    "tags": self.config.get("node.tags", []),
                    "version": "11.0.0",
                    "git_commit": self.ota_engine.get_current_commit() if self.ota_engine else "",
                    "capture": self.capture.get_status() if self.capture else {},
                    "ocr": self.ocr.get_status() if self.ocr else {},
                    "storage": await asyncio.to_thread(self.storage.get_storage_usage),
                    "metrics": (await asyncio.to_thread(self.storage.get_recent_system_metrics, 1) or [{}])[-1],
                    "active_app": self.telemetry.current_window.get("process_name", "Unknown") if self.telemetry else "Unknown",
                    "window_title": self.telemetry.current_window.get("title", "Unknown") if self.telemetry else "Unknown",
                    "is_afk": bool(self.telemetry.is_afk) if self.telemetry else False,
                }
            if action == "get_frames":
                data = await asyncio.to_thread(
                    self.storage.get_frames,
                    int(p.get("limit", 40)),
                    int(p.get("offset", 0)),
                    p.get("process"),
                    p.get("date"),
                )
                return {"ok": True, **data}
            if action == "get_frame_image":
                raw, mime = await asyncio.to_thread(
                    self.storage.get_frame_image_bytes,
                    int(p["frame_id"]),
                    bool(p.get("thumb", False)),
                )
                if not raw:
                    return {"ok": False, "code": 404, "error": "Frame not found"}
                return {
                    "ok": True,
                    "mime": mime,
                    "data_b64": base64.b64encode(raw).decode("ascii"),
                }
            if action == "get_ocr_boxes":
                boxes = await asyncio.to_thread(self.storage.get_ocr_boxes, int(p["frame_id"]))
                return {"ok": True, "boxes": boxes}
            if action == "get_timeline":
                blocks = await asyncio.to_thread(
                    self.storage.get_timeline, int(p.get("hours", 24)), p.get("date")
                )
                return {"ok": True, "timeline": blocks}
            if action == "get_summary":
                summary = await asyncio.to_thread(self.storage.get_summary, int(p.get("days", 7)))
                return {"ok": True, **summary}
            if action == "search_frames":
                res = await asyncio.to_thread(
                    self.storage.search_frames,
                    str(p.get("q", "")),
                    p.get("start"),
                    p.get("end"),
                    p.get("process"),
                    int(p.get("page", 1)),
                    int(p.get("per_page", 20)),
                )
                return {"ok": True, **res}
            if action == "search_keystrokes":
                res = await asyncio.to_thread(
                    self.storage.search_keystrokes,
                    str(p.get("q", "")),
                    p.get("start"),
                    p.get("end"),
                    int(p.get("page", 1)),
                    int(p.get("per_page", 20)),
                )
                return {"ok": True, **res}
            if action == "get_keyboard_heatmap":
                return {
                    "ok": True,
                    **await asyncio.to_thread(
                        self.storage.get_keyboard_heatmap, p.get("start"), p.get("end")
                    ),
                }
            if action == "get_mouse_heatmap":
                return {
                    "ok": True,
                    **await asyncio.to_thread(
                        self.storage.get_mouse_heatmap,
                        p.get("start"),
                        p.get("end"),
                        p.get("monitor_id"),
                        int(p.get("grid_w", 64)),
                        int(p.get("grid_h", 36)),
                    ),
                }
            if action == "get_dvr_overlay":
                return {
                    "ok": True,
                    **await asyncio.to_thread(
                        self.storage.get_dvr_input_overlay,
                        float(p.get("start", 0)),
                        float(p.get("end", time.time())),
                        p.get("monitor_id"),
                    ),
                }
            if action == "get_activity_buckets":
                return {
                    "ok": True,
                    "buckets": await asyncio.to_thread(
                        self.storage.get_activity_buckets,
                        float(p.get("start", time.time() - 86400)),
                        float(p.get("end", time.time())),
                    ),
                }
            if action == "get_system_metrics":
                return {
                    "ok": True,
                    "metrics": await asyncio.to_thread(
                        self.storage.get_recent_system_metrics, int(p.get("limit", 120))
                    ),
                }
            if action == "peek_frame":
                if not self.kvm:
                    return {"ok": False, "error": "KVM service unavailable"}
                return await asyncio.to_thread(
                    self.kvm.grab_peek_frame,
                    int(p.get("monitor_id", 1)),
                    int(p.get("max_width", 1280)),
                    int(p.get("quality", 65)),
                    bool(p.get("force_full", False)),
                )
            if action == "list_processes":
                if not self.kvm:
                    return {"ok": False, "error": "KVM service unavailable"}
                return {
                    "ok": True,
                    "processes": await asyncio.to_thread(
                        self.kvm.list_processes, int(p.get("limit", 60)), str(p.get("sort_by", "cpu"))
                    ),
                }
            if action == "git_history":
                if not self.ota_engine:
                    return {"ok": True, "history": [], "current_commit": ""}
                return {
                    "ok": True,
                    "current_commit": await asyncio.to_thread(self.ota_engine.get_current_commit),
                    "history": await asyncio.to_thread(self.ota_engine.get_git_history, int(p.get("limit", 15))),
                }
            if action == "get_config":
                return {"ok": True, "config": self.config.to_dict(mask_secrets=True)}

            # --- Privileged Actions (Ed25519 Signed on Managed Agents) ---
            if action == "remote_shell":
                if not self.config.get("remote.allow_remote_shell", True):
                    return {"ok": False, "code": 403, "error": "Remote shell disabled on this node"}
                if self.shell_runner is None:
                    return {"ok": False, "error": "AdminShellRunner unavailable"}
                cmd = str(p.get("command") or "")
                shell_type = str(p.get("shell") or "powershell")
                timeout_s = int(p.get("timeout_sec", self.config.get("remote.shell_default_timeout_sec", 120)))
                res = await asyncio.to_thread(
                    self.shell_runner.execute,
                    cmd,
                    shell_type,
                    timeout_s,
                    None,
                    str(p.get("actor", "owner")),
                    on_shell_chunk,
                )
                await asyncio.to_thread(
                    self.storage.record_command_audit,
                    str(self.config.get("node.node_id") or ""),
                    str(p.get("actor", "owner")),
                    cmd,
                    shell_type,
                    int(res["exit_code"]),
                    int(res["duration_ms"]),
                    (res.get("stdout", "") + res.get("stderr", ""))[:4000],
                )
                return res
            if action == "kvm_input":
                if not self.kvm:
                    return {"ok": False, "error": "KVM service unavailable"}
                return await asyncio.to_thread(
                    self.kvm.inject_input, p.get("event", p), bool(p.get("dry_run", False))
                )
            if action == "power_action":
                if not self.kvm:
                    return {"ok": False, "error": "KVM service unavailable"}
                return await asyncio.to_thread(
                    self.kvm.execute_power_action, str(p.get("power_action", "")), bool(p.get("dry_run", False))
                )
            if action == "kill_process":
                if not self.kvm:
                    return {"ok": False, "error": "KVM service unavailable"}
                return await asyncio.to_thread(self.kvm.kill_process, int(p["pid"]))
            if action == "capture_control":
                op = str(p.get("op", ""))
                if not self.capture:
                    return {"ok": False, "error": "Capture service unavailable"}
                if op == "pause":
                    self.capture.pause()
                    return {"ok": True, "paused": True}
                if op == "resume":
                    self.capture.resume()
                    return {"ok": True, "paused": False}
                if op == "suspend":
                    mins = int(p.get("minutes", 10))
                    self.capture.suspend(mins * 60)
                    return {"ok": True, "suspended_minutes": mins}
                if op == "capture_now":
                    return await self.capture.capture_once(force_save=True)
                return {"ok": False, "error": f"Unknown capture_control op: {op}"}
            if action == "update_config":
                patch = p.get("config", {})
                if isinstance(patch, dict):
                    self.config.update(patch)
                return {"ok": True, "config": self.config.to_dict(mask_secrets=True)}
            if action == "ota_apply":
                if not self.ota_engine:
                    return {"ok": False, "error": "OTA engine unavailable"}
                res = await asyncio.to_thread(
                    self.ota_engine.apply_git_target,
                    str(p.get("target_ref", "origin/main")),
                    bool(p.get("fetch_remote", True)),
                )
                return {"ok": bool(res.get("success")), **res}
            if action == "redact_frame":
                ok = await asyncio.to_thread(
                    self.storage.redact_frame_region,
                    int(p["frame_id"]),
                    float(p["x_norm"]),
                    float(p["y_norm"]),
                    float(p["w_norm"]),
                    float(p["h_norm"]),
                )
                return {"ok": ok}
            if action == "file_upload":
                if not self.kvm:
                    return {"ok": False, "error": "KVM service unavailable"}
                return await asyncio.to_thread(
                    self.kvm.save_uploaded_file, str(p["filename"]), str(p["data_b64"])
                )
            if action == "file_download":
                if not self.kvm:
                    return {"ok": False, "error": "KVM service unavailable"}
                return await asyncio.to_thread(
                    self.kvm.read_file_for_download, str(p["path"])
                )

            return {"ok": False, "code": 404, "error": f"Unknown action: {action}"}
        except Exception as exc:
            logger.error("Dispatch error (%s): %s", action, exc, exc_info=True)
            return {"ok": False, "code": 500, "error": str(exc)}


class FleetAgentClient:
    """Persistent outbound WSS/WS reverse-tunnel client dialing the Owner Hub."""

    def __init__(self, config, dispatcher: NodeCommandDispatcher):
        self.config = config
        self.dispatcher = dispatcher
        self.running = False
        self.connected = False
        self.active_hub_url: str = ""
        self._task: Optional[asyncio.Task] = None
        self._ws: Optional[AsyncWSProtoClient] = None

    async def start(self) -> None:
        if self.running:
            return
        self.running = True
        self._task = asyncio.create_task(self._connect_loop())

    async def stop(self) -> None:
        self.running = False
        if self._ws is not None:
            await self._ws.close()
        if self._task:
            self._task.cancel()
            try:
                await self._task
            except asyncio.CancelledError:
                pass
            self._task = None
        self.connected = False

    def _resolve_locator_wss_url(self) -> str:
        loc_url = str(self.config.get("network.locator_url") or "").strip().rstrip("/")
        read_tok = str(self.config.get("network.locator_read_token") or "").strip()
        if not loc_url or not read_tok:
            return ""
        try:
            req = urllib.request.Request(
                f"{loc_url}/hub",
                method="GET",
                headers={
                    "Authorization": f"Bearer {read_tok}",
                    "User-Agent": "SuperLoggerV11-Agent/11.1",
                },
            )
            with urllib.request.urlopen(req, timeout=8.0) as resp:
                if resp.status == 200:
                    data = json.loads(resp.read().decode("utf-8"))
                    wss = str(data.get("wss_url") or "").strip()
                    if wss.startswith("wss://"):
                        return wss
        except Exception as exc:
            logger.debug("Locator resolve failed (%s): %s", loc_url, exc)
        return ""

    async def _connect_loop(self) -> None:
        backoff = 1.0
        idx = 0
        while self.running:
            urls = list(self.config.get("network.hub_wss_urls", []) or [])
            tok = str(self.config.get("auth.enrollment_token") or "")
            loc_url = str(self.config.get("network.locator_url") or "").strip()
            if not tok or (not urls and not loc_url):
                self.connected = False
                await asyncio.sleep(5.0)
                continue

            # Auto-discover latest live WSS tunnel URL from permanent Cloudflare Worker Locator
            if loc_url:
                fresh = await asyncio.to_thread(self._resolve_locator_wss_url)
                if fresh:
                    if fresh not in urls:
                        urls.insert(0, fresh)
                        # Keep list compact (fresh locator URL + at most 2 fallback URLs)
                        self.config.set("network.hub_wss_urls", urls[:3])
                    elif urls[0] != fresh:
                        urls.remove(fresh)
                        urls.insert(0, fresh)
                        idx = 0

            if not urls:
                self.connected = False
                await asyncio.sleep(backoff)
                backoff = min(20.0, backoff * 1.6)
                continue

            url = urls[idx % len(urls)]
            idx += 1
            node_id = str(self.config.get("node.node_id"))
            # Attach node_id query parameter for Cloudflare Durable Objects relay routing
            if "token=" in url and "node_id=" not in url:
                sep = "&" if "?" in url else "?"
                connect_url = f"{url}{sep}node_id={node_id}"
            else:
                connect_url = url
            ws = AsyncWSProtoClient(connect_url)
            self._ws = ws
            try:
                await ws.connect(timeout=12.0)
                ts = time.time()
                hello = {
                    "type": "agent_hello",
                    "node_id": node_id,
                    "node_name": str(self.config.get("node.node_name")),
                    "tags": self.config.get("node.tags", []),
                    "version": "11.0.0",
                    "git_commit": self.dispatcher.ota_engine.get_current_commit()
                    if self.dispatcher.ota_engine
                    else "",
                    "ts": int(ts),
                    "proof": compute_agent_handshake_proof(tok, node_id, ts),
                }
                await ws.send_json(hello)
                ack = await ws.recv_json(timeout=10.0)
                if not ack or ack.get("type") != "hub_ack" or not ack.get("ok"):
                    raise ConnectionError(f"Hub rejected hello: {ack}")

                self.connected = True
                self.active_hub_url = url
                backoff = 1.0
                logger.info("Connected outbound WSS tunnel to Hub: %s", url)

                while self.running:
                    try:
                        msg = await ws.recv_json(timeout=25.0)
                    except asyncio.TimeoutError:
                        await ws.send_json({"type": "ping", "ts": time.time()})
                        continue
                    if msg is None:
                        break
                    mtype = msg.get("type")
                    if mtype == "rpc_req":
                        asyncio.create_task(self._handle_rpc(ws, msg))
                    elif mtype == "ping":
                        await ws.send_json({"type": "pong", "ts": time.time()})
            except asyncio.CancelledError:
                break
            except Exception as exc:
                logger.debug("Outbound WSS disconnected (%s): %s", url, exc)
            finally:
                self.connected = False
                await ws.close()
                self._ws = None

            if self.running:
                await asyncio.sleep(backoff)
                backoff = min(20.0, backoff * 1.6)

    async def _handle_rpc(self, ws: AsyncWSProtoClient, msg: Dict[str, Any]) -> None:
        req_id = msg.get("req_id")
        action = str(msg.get("action") or "")
        params = msg.get("params") or {}
        envelope = msg.get("envelope")
        res = await self.dispatcher.dispatch(action, params=params, envelope=envelope)
        try:
            await ws.send_json({"type": "rpc_res", "req_id": req_id, "result": res})
        except Exception:
            pass
