// Super Logger v11 — Permanent Cloudflare Durable Objects WebSocket Relay ($0 Free Tier)
// Single permanent URL forever: wss://sl11-relay.<subdomain>.workers.dev
// Zero cloudflared, zero trycloudflare.com, zero Error 1016, zero domain needed.
// End-to-end Ed25519 signatures stay strictly between Owner Hub and Agents;
// Cloudflare NEVER sees your Owner private key or Master Password.

import { DurableObject } from "cloudflare:workers";

async function timingSafeEqualStr(a, b) {
  if (typeof a !== "string" || typeof b !== "string" || !a || !b) return false;
  const enc = new TextEncoder();
  const ha = await crypto.subtle.digest("SHA-256", enc.encode(a));
  const hb = await crypto.subtle.digest("SHA-256", enc.encode(b));
  return crypto.subtle.timingSafeEqual(new Uint8Array(ha), new Uint8Array(hb));
}

function extractToken(request, url) {
  const auth = request.headers.get("Authorization") || "";
  if (auth.toLowerCase().startsWith("bearer ")) return auth.slice(7).trim();
  const hdr = (request.headers.get("X-SL11-Token") || "").trim();
  if (hdr) return hdr;
  return (url.searchParams.get("token") || "").trim();
}

function jsonResp(obj, status = 200) {
  return new Response(JSON.stringify(obj), {
    status,
    headers: { "Content-Type": "application/json; charset=utf-8", "Cache-Control": "no-store" },
  });
}

export class FleetRelayDO extends DurableObject {
  constructor(ctx, env) {
    super(ctx, env);
  }

  _sendSafe(ws, obj) {
    try {
      ws.send(JSON.stringify(obj));
      return true;
    } catch {
      return false;
    }
  }

  _getHubSocket() {
    const hubs = this.ctx.getWebSockets("hub");
    return hubs.length > 0 ? hubs[hubs.length - 1] : null;
  }

  _listAgentIds() {
    const ids = new Set();
    for (const ws of this.ctx.getWebSockets()) {
      for (const tag of this.ctx.getTags(ws)) {
        if (tag.startsWith("agent:")) ids.add(tag.slice(6));
      }
    }
    return Array.from(ids);
  }

  async fetch(request) {
    const url = new URL(request.url);
    const path = url.pathname.replace(/\/+$/, "") || "/";

    if (path === "/health") {
      const hub = this._getHubSocket();
      return jsonResp({
        ok: true,
        service: "sl11-relay",
        hub_online: Boolean(hub),
        agent_count: this._listAgentIds().length,
      });
    }

    const upgrade = (request.headers.get("Upgrade") || "").toLowerCase();
    if (upgrade !== "websocket") {
      return jsonResp({ ok: false, error: "WebSocket upgrade required" }, 426);
    }

    const pair = new WebSocketPair();
    const [client, server] = Object.values(pair);

    if (path === "/hub-ws") {
      // Close any previous stale hub socket cleanly
      for (const old of this.ctx.getWebSockets("hub")) {
        try { old.close(1000, "Replaced by new hub connection"); } catch {}
      }
      this.ctx.acceptWebSocket(server, ["hub"]);
      this._sendSafe(server, { type: "relay_ready", role: "hub", agents: this._listAgentIds() });
      return new Response(null, { status: 101, webSocket: client });
    }

    if (path === "/agent-ws") {
      const nodeId = (url.searchParams.get("node_id") || "").replace(/[^a-zA-Z0-9._-]/g, "").slice(0, 64);
      if (!nodeId) {
        return jsonResp({ ok: false, error: "node_id required" }, 400);
      }
      // Close any stale socket for the same node_id
      for (const old of this.ctx.getWebSockets(`agent:${nodeId}`)) {
        try { old.close(1000, "Replaced by reconnect"); } catch {}
      }
      this.ctx.acceptWebSocket(server, ["agent", `agent:${nodeId}`]);
      return new Response(null, { status: 101, webSocket: client });
    }

    return jsonResp({ ok: false, error: "Not found" }, 404);
  }

  async webSocketMessage(ws, message) {
    if (typeof message !== "string") return;
    let data;
    try {
      data = JSON.parse(message);
    } catch {
      return;
    }

    if (data && data.type === "ping") {
      this._sendSafe(ws, { type: "pong", ts: Date.now() / 1000 });
      return;
    }

    const tags = this.ctx.getTags(ws);
    if (tags.includes("hub")) {
      // Hub -> Relay -> specific Agent
      if (data.type === "relay_to_agent" && data.node_id && data.payload) {
        const targets = this.ctx.getWebSockets(`agent:${data.node_id}`);
        if (targets.length === 0) {
          if (data.payload.type === "rpc_req" && data.payload.req_id) {
            this._sendSafe(ws, {
              type: "relay_agent_msg",
              node_id: data.node_id,
              payload: {
                type: "rpc_res",
                req_id: data.payload.req_id,
                result: { ok: false, code: 404, error: `Node '${data.node_id}' is not connected to relay` },
              },
            });
          }
          return;
        }
        const target = targets[targets.length - 1];
        this._sendSafe(target, data.payload);
      }
      return;
    }

    // Agent -> Relay -> Hub
    const agentTag = tags.find((t) => t.startsWith("agent:"));
    if (!agentTag) return;
    const nodeId = agentTag.slice(6);
    const hub = this._getHubSocket();
    if (!hub) {
      if (data.type === "agent_hello") {
        this._sendSafe(ws, { type: "hub_ack", ok: false, error: "Owner Hub is currently offline" });
      }
      return;
    }
    this._sendSafe(hub, { type: "relay_agent_msg", node_id: nodeId, payload: data });
  }

  async webSocketClose(ws) {
    const tags = this.ctx.getTags(ws);
    const agentTag = tags.find((t) => t.startsWith("agent:"));
    if (agentTag) {
      const nodeId = agentTag.slice(6);
      const hub = this._getHubSocket();
      if (hub) {
        this._sendSafe(hub, { type: "relay_agent_left", node_id: nodeId });
      }
    }
  }

  async webSocketError(ws) {
    await this.webSocketClose(ws);
  }
}

export default {
  async fetch(request, env) {
    const url = new URL(request.url);
    const path = url.pathname.replace(/\/+$/, "") || "/";

    if (path === "/" || path === "/health") {
      const stub = env.FLEET_RELAY.getByName("primary");
      return stub.fetch(new Request("https://internal/health"));
    }

    if (path === "/hub-ws") {
      const tok = extractToken(request, url);
      if (!(await timingSafeEqualStr(tok, env.ADMIN_TOKEN || ""))) {
        return jsonResp({ ok: false, error: "Unauthorized" }, 401);
      }
      const stub = env.FLEET_RELAY.getByName("primary");
      return stub.fetch(request);
    }

    if (path === "/agent-ws") {
      const tok = extractToken(request, url);
      const okRead = await timingSafeEqualStr(tok, env.READ_TOKEN || "");
      const okAdmin = okRead ? false : await timingSafeEqualStr(tok, env.ADMIN_TOKEN || "");
      if (!okRead && !okAdmin) {
        return jsonResp({ ok: false, error: "Unauthorized" }, 401);
      }
      const stub = env.FLEET_RELAY.getByName("primary");
      return stub.fetch(request);
    }

    return jsonResp({ ok: false, error: "Not found" }, 404);
  },
};
