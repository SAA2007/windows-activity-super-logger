// Super Logger v11 — Permanent Auto-Discovery Locator Worker ($0 Cloudflare Workers + KV)
// Holds ONLY the Hub's latest live WSS Quick Tunnel URL so clients never need re-enrolling.
// Secrets (`ADMIN_TOKEN`, `READ_TOKEN`) are injected as Worker secret bindings — never hardcoded.

const KV_KEY = "current_hub";

async function timingSafeEqualStr(a, b) {
  if (typeof a !== "string" || typeof b !== "string" || !a || !b) return false;
  const enc = new TextEncoder();
  const ha = await crypto.subtle.digest("SHA-256", enc.encode(a));
  const hb = await crypto.subtle.digest("SHA-256", enc.encode(b));
  return crypto.subtle.timingSafeEqual(new Uint8Array(ha), new Uint8Array(hb));
}

function extractBearer(request) {
  const auth = request.headers.get("Authorization") || "";
  if (auth.toLowerCase().startsWith("bearer ")) return auth.slice(7).trim();
  return (request.headers.get("X-SL11-Token") || "").trim();
}

function jsonResp(obj, status = 200) {
  return new Response(JSON.stringify(obj), {
    status,
    headers: {
      "Content-Type": "application/json; charset=utf-8",
      "Cache-Control": "no-store",
    },
  });
}

export default {
  async fetch(request, env) {
    try {
      const url = new URL(request.url);
      const path = url.pathname.replace(/\/+$/, "") || "/";

      if (path === "/" || path === "/health") {
        const raw = await env.SL11_LOCATOR_KV.get(KV_KEY);
        return jsonResp({
          ok: true,
          service: "sl11-locator",
          has_hub: Boolean(raw),
        });
      }

      if (path === "/update" && request.method === "POST") {
        const tok = extractBearer(request);
        const okAdmin = await timingSafeEqualStr(tok, env.ADMIN_TOKEN || "");
        if (!okAdmin) return jsonResp({ ok: false, error: "Unauthorized" }, 401);

        let body;
        try {
          body = await request.json();
        } catch {
          return jsonResp({ ok: false, error: "Invalid JSON" }, 400);
        }

        const publicUrl = String(body.public_url || "").trim().replace(/\/+$/, "");
        const wssUrl = String(body.wss_url || "").trim();
        if (!publicUrl.startsWith("https://") || !wssUrl.startsWith("wss://")) {
          return jsonResp(
            { ok: false, error: "public_url must start with https:// and wss_url with wss://" },
            400
          );
        }
        if (publicUrl.includes("://api.trycloudflare.com") || publicUrl.includes("://www.trycloudflare.com")) {
          return jsonResp({ ok: false, error: "Invalid tunnel URL (api/www host)" }, 400);
        }

        const record = {
          public_url: publicUrl,
          wss_url: wssUrl,
          node_name: String(body.node_name || "").slice(0, 80),
          updated_at: Date.now() / 1000,
        };
        await env.SL11_LOCATOR_KV.put(KV_KEY, JSON.stringify(record));
        return jsonResp({ ok: true, ...record });
      }

      if (path === "/hub" && request.method === "GET") {
        const tok = extractBearer(request);
        const okRead = await timingSafeEqualStr(tok, env.READ_TOKEN || "");
        const okAdmin = okRead ? false : await timingSafeEqualStr(tok, env.ADMIN_TOKEN || "");
        if (!okRead && !okAdmin) return jsonResp({ ok: false, error: "Unauthorized" }, 401);

        const raw = await env.SL11_LOCATOR_KV.get(KV_KEY);
        if (!raw) return jsonResp({ ok: false, error: "No active hub published yet" }, 404);
        const record = JSON.parse(raw);
        return jsonResp({ ok: true, ...record });
      }

      return jsonResp({ ok: false, error: "Not found" }, 404);
    } catch (err) {
      console.error(JSON.stringify({ msg: "locator_error", error: String(err) }));
      return jsonResp({ ok: false, error: "Internal error" }, 500);
    }
  },
};
