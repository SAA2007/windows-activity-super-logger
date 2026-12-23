"""Owner Hub Manager: outbound WSS multiplexer, Ed25519 signer, federated search,
enrollment bundle generator & optional `cloudflared --protocol http2` tunnel runner.
"""

from __future__ import annotations

import asyncio
import hmac
import json
import logging
import os
import re
import secrets
import shutil
import subprocess
import threading
import time
import urllib.request
import uuid
from typing import Any, Dict, List, Optional

from core.security import (
    create_join_token,
    generate_ed25519_keypair,
    sign_owner_command,
)
from services.fleet_agent import (
    PRIVILEGED_ACTIONS,
    AsyncWSProtoClient,
    NodeCommandDispatcher,
    canonical_json_bytes,
    compute_agent_handshake_proof,
)

logger = logging.getLogger(__name__)
CREATE_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0) if os.name == "nt" else 0
_TRYCLOUDFLARE_RE = re.compile(r"https://(?!api\.|www\.)[a-zA-Z0-9]+-[a-zA-Z0-9-]+\.trycloudflare\.com")


class CloudflaredTunnelManager:
    """Zero-UDP Cloudflare HTTP/2 tunnel wrapper with auto-reconnect watchdog.

    Supports:
    - Permanent Named Tunnel (`network.cloudflared_tunnel_token` + `network.cloudflared_public_url`)
      for a fixed URL that survives reboots, Wi-Fi changes & Hub restarts forever.
    - Quick Tunnel fallback (`trycloudflare.com`) when no Named Tunnel token is configured.
    """

    def __init__(self, config):
        self.config = config
        self._proc: Optional[subprocess.Popen] = None
        self._public_url: str = ""
        self._running = False
        self._mode: str = "quick"
        self._local_port: int = 8110
        self._lock = threading.Lock()
        self._stop_event = threading.Event()
        self._watchdog_thread: Optional[threading.Thread] = None
        self._last_published_url: str = ""
        self._last_published_ts: float = 0.0

    def publish_to_locator(self, public_url: str) -> bool:
        """Publish the active HTTPS/WSS tunnel URL to the permanent Cloudflare Worker Locator."""
        loc_url = str(self.config.get("network.locator_url") or "").strip().rstrip("/")
        adm_tok = str(self.config.get("network.locator_admin_token") or "").strip()
        if not loc_url or not adm_tok or not public_url or not public_url.startswith("https://"):
            return False
        if "api.trycloudflare.com" in public_url.lower() or "www.trycloudflare.com" in public_url.lower():
            return False
        wss_url = public_url.replace("https://", "wss://") + "/api/v11/fleet/agent-ws"
        payload = json.dumps(
            {
                "public_url": public_url,
                "wss_url": wss_url,
                "node_name": str(self.config.get("node.node_name") or ""),
            }
        ).encode("utf-8")
        try:
            req = urllib.request.Request(
                f"{loc_url}/update",
                data=payload,
                method="POST",
                headers={
                    "Content-Type": "application/json",
                    "Authorization": f"Bearer {adm_tok}",
                    "User-Agent": "SuperLoggerV11-Hub/11.1",
                },
            )
            with urllib.request.urlopen(req, timeout=8.0) as resp:
                if resp.status == 200:
                    self._last_published_url = public_url
                    self._last_published_ts = time.time()
                    logger.info("Published live Hub URL to permanent Locator: %s -> %s", loc_url, public_url)
                    return True
        except Exception as exc:
            logger.warning("Locator publish failed (%s): %s", loc_url, exc)
        return False

    def _build_command(self, local_port: int) -> tuple[List[str], str]:
        cf_bin = shutil.which("cloudflared") or ""
        proto = str(self.config.get("network.cloudflared_protocol", "http2") or "http2")
        token = str(self.config.get("network.cloudflared_tunnel_token") or "").strip()
        if token:
            return [cf_bin, "tunnel", "--protocol", proto, "--no-autoupdate", "run", "--token", token], "named"
        return [cf_bin, "tunnel", "--protocol", proto, "--no-autoupdate", "--url", f"http://127.0.0.1:{int(local_port)}"], "quick"

    def _configured_public_url(self) -> str:
        raw = str(self.config.get("network.cloudflared_public_url") or "").strip().rstrip("/")
        if not raw:
            return ""
        if raw.startswith("wss://"):
            raw = "https://" + raw[len("wss://"):]
        if raw.endswith("/api/v11/fleet/agent-ws"):
            raw = raw[: -len("/api/v11/fleet/agent-ws")]
        if not raw.startswith("https://") and not raw.startswith("http://"):
            raw = "https://" + raw
        return raw.rstrip("/")

    def _spawn_once(self, local_port: int) -> bool:
        cf_bin = shutil.which("cloudflared")
        if not cf_bin:
            return False
        cmd, mode = self._build_command(local_port)
        self._mode = mode
        if mode == "named":
            self._public_url = self._configured_public_url()
            if self._public_url:
                threading.Thread(target=self.publish_to_locator, args=(self._public_url,), daemon=True).start()
        try:
            proc = subprocess.Popen(
                cmd,
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                text=True,
                encoding="utf-8",
                errors="replace",
                creationflags=CREATE_NO_WINDOW,
            )
            with self._lock:
                self._proc = proc
            threading.Thread(target=self._watch_output, args=(proc,), daemon=True).start()
            logger.info("cloudflared HTTP/2 tunnel started (mode=%s, pid=%s)", mode, proc.pid)
            return True
        except Exception as exc:
            logger.error("cloudflared start failed: %s", exc)
            return False

    def start(self, local_port: int) -> bool:
        if not shutil.which("cloudflared"):
            return False
        self._local_port = int(local_port)
        with self._lock:
            if self._running and self._proc is not None and self._proc.poll() is None:
                return True
        self._stop_event.clear()
        self._running = True
        ok = self._spawn_once(self._local_port)
        if self._watchdog_thread is None or not self._watchdog_thread.is_alive():
            self._watchdog_thread = threading.Thread(target=self._watchdog_loop, daemon=True)
            self._watchdog_thread.start()
        return ok

    def _watchdog_loop(self) -> None:
        backoff = 2.0
        while self._running and not self._stop_event.is_set():
            if self._stop_event.wait(3.0):
                break
            with self._lock:
                alive = self._proc is not None and self._proc.poll() is None
            if alive:
                backoff = 2.0
                if (
                    self._public_url
                    and (self._public_url != self._last_published_url or (time.time() - self._last_published_ts) > 300.0)
                ):
                    self.publish_to_locator(self._public_url)
                continue
            if not self._running:
                break
            logger.warning("cloudflared exited unexpectedly; auto-reconnecting in %.0fs...", backoff)
            if self._stop_event.wait(backoff):
                break
            self._spawn_once(self._local_port)
            backoff = min(30.0, backoff * 1.6)

    def _watch_output(self, proc: subprocess.Popen) -> None:
        if proc.stdout is None:
            return
        try:
            for line in proc.stdout:
                m = _TRYCLOUDFLARE_RE.search(line)
                if m and self._mode == "quick":
                    new_url = m.group(0)
                    if "api.trycloudflare.com" in new_url.lower() or "www.trycloudflare.com" in new_url.lower():
                        continue
                    changed = new_url != self._public_url
                    self._public_url = new_url
                    logger.info("Cloudflare HTTP/2 quick tunnel active: %s", self._public_url)
                    if changed:
                        self.publish_to_locator(self._public_url)
        finally:
            try:
                proc.stdout.close()
            except Exception:
                pass

    def stop(self) -> None:
        self._running = False
        self._stop_event.set()
        with self._lock:
            proc = self._proc
            self._proc = None
        if proc is not None and proc.poll() is None:
            try:
                proc.terminate()
                proc.wait(timeout=3.0)
            except Exception:
                try:
                    proc.kill()
                except Exception:
                    pass
        if self._mode == "quick":
            self._public_url = ""

    def get_status(self) -> Dict[str, Any]:
        with self._lock:
            alive = self._proc is not None and self._proc.poll() is None
        token_set = bool(str(self.config.get("network.cloudflared_tunnel_token") or "").strip())
        loc_url = str(self.config.get("network.locator_url") or "").strip().rstrip("/")
        mode = "named" if token_set else self._mode
        pub = self._configured_public_url() if token_set else self._public_url
        return {
            "available": shutil.which("cloudflared") is not None,
            "running": alive,
            "mode": mode,
            "permanent": bool((token_set and pub) or loc_url),
            "locator_url": loc_url,
            "locator_published": bool(loc_url and self._last_published_url and self._last_published_url == pub),
            "protocol": str(self.config.get("network.cloudflared_protocol", "http2")),
            "public_url": pub,
            "public_wss_url": (
                pub.replace("https://", "wss://").replace("http://", "ws://") + "/api/v11/fleet/agent-ws"
                if pub
                else ""
            ),
        }


class _RelayAgentProxy:
    """Adapter presenting a relayed remote agent with the same `send_json` interface as a direct WebSocket."""

    def __init__(self, relay_client: "HubRelayClient", node_id: str):
        self.relay = relay_client
        self.node_id = node_id

    async def send_json(self, payload: Dict[str, Any]) -> None:
        await self.relay.send_to_agent(self.node_id, payload)


class HubRelayClient:
    """Outbound persistent WSS client connecting Owner Hub to permanent Cloudflare Durable Objects relay (`sl11-relay`)."""

    def __init__(self, hub: "FleetHubManager"):
        self.hub = hub
        self.config = hub.config
        self.running = False
        self.connected = False
        self.last_error: str = ""
        self._task: Optional[asyncio.Task] = None
        self._ws: Optional[AsyncWSProtoClient] = None
        self._send_lock = asyncio.Lock()

    def _relay_url(self) -> str:
        return str(self.config.get("network.relay_wss_url") or "").strip().rstrip("/")

    def _admin_token(self) -> str:
        return str(self.config.get("network.relay_admin_token") or "").strip()

    def is_configured(self) -> bool:
        return bool(self._relay_url() and self._admin_token())

    def get_status(self) -> Dict[str, Any]:
        return {
            "configured": self.is_configured(),
            "connected": self.connected,
            "relay_wss_url": self._relay_url(),
            "last_error": self.last_error,
        }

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
        self._drop_relayed_agents()

    async def _send_raw(self, obj: Dict[str, Any]) -> None:
        ws = self._ws
        if ws is None or not self.connected:
            raise ConnectionError("Hub relay WebSocket is not connected")
        async with self._send_lock:
            await ws.send_json(obj)

    async def send_to_agent(self, node_id: str, payload: Dict[str, Any]) -> None:
        await self._send_raw({"type": "relay_to_agent", "node_id": node_id, "payload": payload})

    def _drop_relayed_agents(self) -> None:
        for nid in list(self.hub._agents.keys()):
            info = self.hub._agents.get(nid)
            proxy = info.get("ws") if info else None
            if isinstance(proxy, _RelayAgentProxy) and proxy.relay is self:
                popped = self.hub._agents.pop(nid)
                popped["status"] = "offline"
                popped["last_seen_ts"] = time.time()
                self.hub._upsert_fleet_node_db(popped)

    async def _handle_agent_msg(self, outer_node_id: str, payload: Dict[str, Any]) -> None:
        if not isinstance(payload, dict):
            return
        mtype = payload.get("type")
        if mtype == "agent_hello":
            hello_node_id = str(payload.get("node_id") or "").strip()
            node_id = hello_node_id or outer_node_id
            if not node_id or (outer_node_id and hello_node_id and outer_node_id != hello_node_id):
                if outer_node_id:
                    await self.send_to_agent(outer_node_id, {"type": "hub_ack", "ok": False, "error": "node_id mismatch"})
                return
            ts = int(payload.get("ts") or 0)
            proof = str(payload.get("proof") or "")
            expected_tok = str(self.config.get("auth.enrollment_token") or "")
            expected_proof = compute_agent_handshake_proof(expected_tok, node_id, ts)
            if (
                not expected_tok
                or abs(time.time() - ts) > 180
                or not hmac.compare_digest(proof, expected_proof)
            ):
                await self.send_to_agent(node_id, {"type": "hub_ack", "ok": False, "error": "Auth failed"})
                return
            proxy = _RelayAgentProxy(self, node_id)
            self.hub._agents[node_id] = {
                "ws": proxy,
                "node_id": node_id,
                "node_name": str(payload.get("node_name") or node_id),
                "tags": payload.get("tags") or [],
                "version": str(payload.get("version") or "11.0.0"),
                "git_commit": str(payload.get("git_commit") or ""),
                "connected_at": time.time(),
                "last_seen_ts": time.time(),
                "status": "online",
                "transport": "cf_relay",
            }
            self.hub._upsert_fleet_node_db(self.hub._agents[node_id])
            await proxy.send_json({"type": "hub_ack", "ok": True, "node_id": node_id})
            logger.info("Managed agent connected via Cloudflare Relay: %s (%s)", node_id, payload.get("node_name"))
            return

        if outer_node_id in self.hub._agents:
            self.hub._agents[outer_node_id]["last_seen_ts"] = time.time()

        if mtype == "rpc_res":
            req_id = str(payload.get("req_id") or "")
            fut = self.hub._pending.pop(req_id, None)
            if fut is not None and not fut.done():
                fut.set_result(payload.get("result") or {})
        elif mtype == "heartbeat" and outer_node_id in self.hub._agents:
            info = self.hub._agents[outer_node_id]
            info["metrics"] = payload.get("metrics") or {}
            info["active_app"] = payload.get("active_app", "Unknown")
            info["window_title"] = payload.get("window_title", "Unknown")
            await self.send_to_agent(outer_node_id, {"type": "pong", "ts": time.time()})
        elif mtype == "ping" and outer_node_id:
            await self.send_to_agent(outer_node_id, {"type": "pong", "ts": time.time()})

    async def _connect_loop(self) -> None:
        backoff = 1.0
        while self.running:
            base = self._relay_url()
            tok = self._admin_token()
            if not base or not tok:
                self.connected = False
                await asyncio.sleep(5.0)
                continue

            sep = "&" if "?" in base else "?"
            connect_url = f"{base}/hub-ws{sep}token={tok}"
            ws = AsyncWSProtoClient(connect_url)
            self._ws = ws
            try:
                await ws.connect(timeout=12.0)
                self.connected = True
                self.last_error = ""
                backoff = 1.0
                logger.info("Owner Hub connected to permanent Cloudflare Relay: %s", base)

                while self.running:
                    try:
                        msg = await ws.recv_json(timeout=25.0)
                    except asyncio.TimeoutError:
                        await self._send_raw({"type": "ping", "ts": time.time()})
                        continue
                    if msg is None:
                        break
                    mtype = msg.get("type")
                    if mtype == "relay_ready":
                        logger.info("Cloudflare Relay ready (agents online at edge: %s)", msg.get("agents") or [])
                    elif mtype == "relay_agent_msg":
                        await self._handle_agent_msg(
                            str(msg.get("node_id") or "").strip(),
                            msg.get("payload") or {},
                        )
                    elif mtype == "relay_agent_left":
                        nid = str(msg.get("node_id") or "").strip()
                        if nid and nid in self.hub._agents:
                            proxy = self.hub._agents[nid].get("ws")
                            if isinstance(proxy, _RelayAgentProxy) and proxy.relay is self:
                                info = self.hub._agents.pop(nid)
                                info["status"] = "offline"
                                info["last_seen_ts"] = time.time()
                                self.hub._upsert_fleet_node_db(info)
                                logger.info("Managed agent disconnected from Cloudflare Relay: %s", nid)
                    elif mtype == "ping":
                        await self._send_raw({"type": "pong", "ts": time.time()})
            except asyncio.CancelledError:
                break
            except Exception as exc:
                self.last_error = str(exc)
                logger.warning("Hub Cloudflare Relay disconnected (%s): %s", base, exc)
            finally:
                self.connected = False
                self._drop_relayed_agents()
                await ws.close()
                self._ws = None

            if self.running:
                await asyncio.sleep(backoff)
                backoff = min(20.0, backoff * 1.6)


class FleetHubManager:
    """Central Owner Hub aggregating connected outbound-WSS managed agents."""

    def __init__(self, config, storage, local_dispatcher: NodeCommandDispatcher):
        self.config = config
        self.storage = storage
        self.local_dispatcher = local_dispatcher
        self.tunnel = CloudflaredTunnelManager(config)
        self.relay_client = HubRelayClient(self)

        self._agents: Dict[str, Dict[str, Any]] = {}
        self._pending: Dict[str, asyncio.Future] = {}
        self._ensure_owner_keys()

    def is_hub_enabled(self) -> bool:
        return self.config.get("node.role") in ("owner_hub", "standalone")

    def _ensure_owner_keys(self) -> None:
        if not self.is_hub_enabled():
            return
        priv = str(self.config.get("auth.owner_private_key_b64") or "")
        pub = str(self.config.get("auth.owner_public_key_b64") or "")
        if not priv or not pub:
            priv, pub = generate_ed25519_keypair()
            self.config.update(
                {
                    "auth": {
                        "owner_private_key_b64": priv,
                        "owner_public_key_b64": pub,
                    }
                }
            )
            logger.info("Generated Owner Ed25519 fleet keypair.")
        if not self.config.get("auth.enrollment_token"):
            self.config.set("auth.enrollment_token", f"sl11tok_{secrets.token_urlsafe(24)}")

    async def handle_agent_websocket(self, websocket) -> None:
        """Accept and multiplex an outbound WebSocket check-in from a Managed Agent."""
        if not self.is_hub_enabled():
            await websocket.close(code=4003, reason="Managed agent cannot act as hub")
            return

        await websocket.accept()
        node_id = ""
        try:
            hello = await asyncio.wait_for(websocket.receive_json(), timeout=10.0)
            if hello.get("type") != "agent_hello":
                await websocket.send_json({"type": "hub_ack", "ok": False, "error": "Expected agent_hello"})
                await websocket.close(code=4001)
                return

            node_id = str(hello.get("node_id") or "").strip()
            ts = int(hello.get("ts") or 0)
            proof = str(hello.get("proof") or "")
            expected_tok = str(self.config.get("auth.enrollment_token") or "")
            expected_proof = compute_agent_handshake_proof(expected_tok, node_id, ts)

            if (
                not node_id
                or not expected_tok
                or abs(time.time() - ts) > 180
                or not hmac.compare_digest(proof, expected_proof)
            ):
                await websocket.send_json({"type": "hub_ack", "ok": False, "error": "Auth failed"})
                await websocket.close(code=4003)
                return

            self._agents[node_id] = {
                "ws": websocket,
                "node_id": node_id,
                "node_name": str(hello.get("node_name") or node_id),
                "tags": hello.get("tags") or [],
                "version": str(hello.get("version") or "11.0.0"),
                "git_commit": str(hello.get("git_commit") or ""),
                "connected_at": time.time(),
                "last_seen_ts": time.time(),
                "status": "online",
            }
            self._upsert_fleet_node_db(self._agents[node_id])
            await websocket.send_json({"type": "hub_ack", "ok": True, "node_id": node_id})
            logger.info("Managed agent connected: %s (%s)", node_id, hello.get("node_name"))

            while True:
                msg = await websocket.receive_json()
                mtype = msg.get("type")
                if node_id in self._agents:
                    self._agents[node_id]["last_seen_ts"] = time.time()
                if mtype == "rpc_res":
                    req_id = str(msg.get("req_id") or "")
                    fut = self._pending.pop(req_id, None)
                    if fut is not None and not fut.done():
                        fut.set_result(msg.get("result") or {})
                elif mtype == "heartbeat" and node_id in self._agents:
                    self._agents[node_id]["metrics"] = msg.get("metrics") or {}
                    self._agents[node_id]["active_app"] = msg.get("active_app", "Unknown")
                    self._agents[node_id]["window_title"] = msg.get("window_title", "Unknown")
                    await websocket.send_json({"type": "pong", "ts": time.time()})
        except Exception as exc:
            logger.debug("Agent WS closed (%s): %s", node_id, exc)
        finally:
            if node_id and node_id in self._agents and self._agents[node_id].get("ws") is websocket:
                info = self._agents.pop(node_id)
                info["status"] = "offline"
                info["last_seen_ts"] = time.time()
                self._upsert_fleet_node_db(info)

    def _upsert_fleet_node_db(self, info: Dict[str, Any]) -> None:
        import json

        try:
            with self.storage._get_conn() as conn:
                conn.execute(
                    """
                    INSERT INTO fleet_nodes (
                        node_id, node_name, role, tags_json, last_seen_ts,
                        status, ip_info, version, git_commit, metrics_json
                    ) VALUES (?, ?, 'managed_agent', ?, ?, ?, '', ?, ?, ?)
                    ON CONFLICT(node_id) DO UPDATE SET
                        node_name = excluded.node_name,
                        tags_json = excluded.tags_json,
                        last_seen_ts = excluded.last_seen_ts,
                        status = excluded.status,
                        version = excluded.version,
                        git_commit = excluded.git_commit,
                        metrics_json = excluded.metrics_json
                    """,
                    (
                        info["node_id"],
                        info.get("node_name", info["node_id"]),
                        json.dumps(info.get("tags", [])),
                        float(info.get("last_seen_ts", time.time())),
                        str(info.get("status", "offline")),
                        str(info.get("version", "")),
                        str(info.get("git_commit", "")),
                        json.dumps(info.get("metrics", {})),
                    ),
                )
                conn.commit()
        except Exception:
            pass

    async def call_node(
        self,
        node_id: str,
        action: str,
        params: Optional[Dict[str, Any]] = None,
        timeout: float = 20.0,
    ) -> Dict[str, Any]:
        if not self.is_hub_enabled():
            return {"ok": False, "code": 403, "error": "Managed agent cannot issue fleet commands"}

        local_id = str(self.config.get("node.node_id") or "")
        if node_id in ("local", local_id, ""):
            return await self.local_dispatcher.dispatch(action, params=params)

        agent = self._agents.get(node_id)
        if not agent:
            return {"ok": False, "code": 404, "error": f"Node '{node_id}' is offline or not connected"}

        p = params or {}
        envelope = None
        if action in PRIVILEGED_ACTIONS:
            priv = str(self.config.get("auth.owner_private_key_b64") or "")
            if not priv:
                return {"ok": False, "code": 500, "error": "Owner Ed25519 private key missing on Hub"}
            envelope = sign_owner_command(
                priv, node_id, action, body=canonical_json_bytes(p)
            )

        req_id = uuid.uuid4().hex
        loop = asyncio.get_running_loop()
        fut = loop.create_future()
        self._pending[req_id] = fut
        try:
            await agent["ws"].send_json(
                {
                    "type": "rpc_req",
                    "req_id": req_id,
                    "action": action,
                    "params": p,
                    "envelope": envelope,
                }
            )
            return await asyncio.wait_for(fut, timeout=timeout)
        except asyncio.TimeoutError:
            self._pending.pop(req_id, None)
            return {"ok": False, "code": 504, "error": f"Node '{node_id}' timed out after {timeout}s"}
        except Exception as exc:
            self._pending.pop(req_id, None)
            return {"ok": False, "code": 502, "error": str(exc)}

    def list_nodes(self) -> List[Dict[str, Any]]:
        import json

        local_card = {
            "node_id": "local",
            "actual_node_id": str(self.config.get("node.node_id")),
            "node_name": str(self.config.get("node.node_name")),
            "role": str(self.config.get("node.role")),
            "status": "online",
            "is_local": True,
            "last_seen_ts": time.time(),
            "version": "11.3.0",
            "git_commit": (
                self.local_dispatcher.ota_engine.get_current_commit()
                if self.local_dispatcher.ota_engine
                else ""
            ),
            "tags": self.config.get("node.tags", []),
        }
        nodes: List[Dict[str, Any]] = [local_card]
        seen = set()

        for nid, info in self._agents.items():
            seen.add(nid)
            nodes.append(
                {
                    "node_id": nid,
                    "node_name": info["node_name"],
                    "role": "managed_agent",
                    "status": "online",
                    "is_local": False,
                    "last_seen_ts": info["last_seen_ts"],
                    "version": info.get("version", "11.0.0"),
                    "git_commit": info.get("git_commit", ""),
                    "tags": info.get("tags", []),
                    "active_app": info.get("active_app", "Unknown"),
                    "window_title": info.get("window_title", "Unknown"),
                    "metrics": info.get("metrics", {}),
                }
            )

        with self.storage._get_conn() as conn:
            for r in conn.execute("SELECT * FROM fleet_nodes ORDER BY last_seen_ts DESC").fetchall():
                nid = r["node_id"]
                if nid in seen:
                    continue
                nodes.append(
                    {
                        "node_id": nid,
                        "node_name": r["node_name"] or nid,
                        "role": r["role"] or "managed_agent",
                        "status": "offline",
                        "is_local": False,
                        "last_seen_ts": float(r["last_seen_ts"] or 0.0),
                        "version": r["version"] or "",
                        "git_commit": r["git_commit"] or "",
                        "tags": json.loads(r["tags_json"] or "[]"),
                        "metrics": json.loads(r["metrics_json"] or "{}"),
                    }
                )
        return nodes

    async def federated_search(
        self,
        query: str,
        start_ts: Optional[float] = None,
        end_ts: Optional[float] = None,
        per_node_limit: int = 15,
    ) -> Dict[str, Any]:
        """Fan out FTS5 frame search across local Hub + all online remote agents in parallel."""
        t0 = time.perf_counter()
        targets = [("local", str(self.config.get("node.node_name")))] + [
            (nid, info["node_name"]) for nid, info in self._agents.items()
        ]

        async def _query_one(nid: str, nname: str) -> tuple[str, Dict[str, Any]]:
            res = await self.call_node(
                nid,
                "search_frames",
                {"q": query, "start": start_ts, "end": end_ts, "page": 1, "per_page": per_node_limit},
                timeout=3.0,
            )
            return nid, {"node_name": nname, **res}

        responses = await asyncio.gather(*[_query_one(nid, nname) for nid, nname in targets], return_exceptions=True)
        merged: List[Dict[str, Any]] = []
        node_stats: Dict[str, Any] = {}

        for item in responses:
            if isinstance(item, Exception):
                continue
            nid, data = item
            node_stats[nid] = {"ok": bool(data.get("ok")), "total": int(data.get("total", 0))}
            for row in data.get("results", []):
                annotated = dict(row)
                annotated["node_id"] = nid
                annotated["node_name"] = data.get("node_name", nid)
                merged.append(annotated)

        merged.sort(key=lambda x: float(x.get("timestamp", 0.0)), reverse=True)
        return {
            "ok": True,
            "query": query,
            "total": len(merged),
            "results": merged,
            "nodes": node_stats,
            "elapsed_sec": round(time.perf_counter() - t0, 4),
        }

    def generate_enrollment_bundle(self, public_hub_wss_url: str = "") -> Dict[str, str]:
        self._ensure_owner_keys()
        relay_url = str(self.config.get("network.relay_wss_url") or "").strip().rstrip("/")
        relay_read_tok = str(self.config.get("network.relay_read_token") or "").strip()
        using_relay = False
        if not public_hub_wss_url:
            if relay_url and relay_read_tok:
                public_hub_wss_url = f"{relay_url}/agent-ws?token={relay_read_tok}"
                using_relay = True
            else:
                t_status = self.tunnel.get_status()
                if t_status.get("public_wss_url"):
                    public_hub_wss_url = t_status["public_wss_url"]
                else:
                    port = int(self.config.get("network.listen_port", 8110))
                    public_hub_wss_url = f"ws://127.0.0.1:{port}/api/v11/fleet/agent-ws"

        join_tok = create_join_token(
            public_hub_wss_url,
            str(self.config.get("auth.enrollment_token")),
            str(self.config.get("auth.owner_public_key_b64")),
            locator_url="" if using_relay else str(self.config.get("network.locator_url") or ""),
            locator_read_token="" if using_relay else str(self.config.get("network.locator_read_token") or ""),
        )
        release_exe_url = (
            "https://github.com/SAA2007/windows-activity-super-logger/releases/latest/download/SuperLogger_v11.exe"
        )
        repo_url = "https://github.com/SAA2007/windows-activity-super-logger.git"
        one_line_exe_cmd = (
            f'$d="$env:LOCALAPPDATA\\SuperLoggerV11"; mkdir $d -Force | Out-Null; '
            f'irm "{release_exe_url}" -OutFile "$d\\SuperLogger_v11.exe"; '
            f'& "$d\\SuperLogger_v11.exe" --install --join "{join_tok}"'
        )
        home_pc_cmd = (
            f'$r="$env:LOCALAPPDATA\\SuperLoggerV11-repo"; '
            f'if(Test-Path "$r\\.git"){{git -C $r pull}}else{{git clone "{repo_url}" $r}}; '
            f'powershell -ExecutionPolicy Bypass -File "$r\\v11\\scripts\\install.ps1" '
            f'-Unattended -Role managed_agent -JoinToken "{join_tok}" -UnattendedHomePc -SetupCloudflared'
        )
        uninstall_cmd = '& "$env:LOCALAPPDATA\\SuperLoggerV11\\SuperLogger_v11.exe" --uninstall --purge'
        linux_sh_url = (
            "https://raw.githubusercontent.com/SAA2007/windows-activity-super-logger/main/v11-linux/scripts/install.sh"
        )
        linux_install_cmd = (
            f'curl -fsSL "{linux_sh_url}" | bash -s -- --join "{join_tok}"'
        )
        linux_system_cmd = (
            f'curl -fsSL "{linux_sh_url}" | sudo bash -s -- --join "{join_tok}" --system'
        )
        linux_uninstall_cmd = 'bash "$HOME/.local/share/super-logger-v11/repo/v11-linux/scripts/uninstall.sh" --purge'
        return {
            "hub_wss_url": public_hub_wss_url,
            "join_token": join_tok,
            "one_line_exe_cmd": one_line_exe_cmd,
            "standard_install_cmd": one_line_exe_cmd,
            "unattended_ksa_pc_cmd": home_pc_cmd,
            "uninstall_cmd": uninstall_cmd,
            "linux_install_cmd": linux_install_cmd,
            "linux_system_cmd": linux_system_cmd,
            "linux_uninstall_cmd": linux_uninstall_cmd,
        }
