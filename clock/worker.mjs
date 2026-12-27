// Cloudflare only schedules work and persists an opaque snapshot. The feed,
// decisions, token and Telegram deliveries all stay on the fixed Render origin.
const ORIGIN = "https://tradergpt-cloud.onrender.com";
const MAX_BYTES = 600000;
const bytes = new TextEncoder();
const json = (data, status = 200) =>
  Response.json(data, { status, headers: { "Cache-Control": "no-store" } });
const deny = () => json({ error: "unavailable" }, 403);
const now = () => Math.floor(Date.now() / 1000);

async function sha(value) {
  const digest = await crypto.subtle.digest("SHA-256", bytes.encode(value));
  return Array.from(new Uint8Array(digest), b => b.toString(16).padStart(2, "0")).join("");
}

function valid(s) {
  return typeof s === "string" && /^[0-9a-f]{64}$/.test(s);
}

function equal(a, b) {
  return valid(a) && valid(b) && crypto.subtle.timingSafeEqual(bytes.encode(a), bytes.encode(b));
}

async function render(env, path, method) {
  if (!valid(env.SCAN_SECRET)) throw Error("not_configured");
  let res;
  try {
    res = await fetch(ORIGIN + path, {
      method, redirect: "manual",
      headers: { Authorization: "Bearer " + env.SCAN_SECRET, "Cache-Control": "no-store",
                 Accept: "application/json", "User-Agent": "TraderGPT-OTC-Clock/1.0" }
    });
  } catch (err) {
    throw Error(err.name === "TypeError" ? "transport_error" : "fetch_error");
  }
  if (!res.ok) throw Error("render_" + res.status);
  if (!res.headers.get("content-type")?.includes("application/json")) throw Error("not_json");
  try { return await res.json(); } catch { throw Error("json_parse_error"); }
}

// Trust on first use, only from the fixed HTTPS Render deployment. Never
// auto-replace the pin or reset data on a mismatch (e.g. token rotation).
async function pair(env) {
  const row = await env.DB.prepare("SELECT client_hash FROM state WHERE id=1").first();
  if (row) return;
  const reply = await render(env, "/internal/pair", "GET");
  if (!valid(reply.client_hash)) throw Error("pair_failed");
  await env.DB.prepare("INSERT OR IGNORE INTO state (id, client_hash) VALUES(1, ?)")
    .bind(reply.client_hash).run();
}

async function snapshot(req, env, key) {
  if (!valid(key) || !["GET", "PUT"].includes(req.method)) return deny();
  const row = await env.DB.prepare("SELECT client_hash, revision, ciphertext FROM state WHERE id=1").first();
  if (!row) return json({ error: "not_paired" }, 503);
  if (!equal(await sha(key), row.client_hash)) return deny();
  if (req.method === "GET") return json({ revision: row.revision, ciphertext: row.ciphertext });

  const length = Number(req.headers.get("Content-Length"));
  if (!length || length > MAX_BYTES) return json({ error: "size" }, 413);
  const obj = await req.json().catch(() => null);
  if (!obj || !Number.isSafeInteger(obj.revision) || obj.revision < 0 ||
      typeof obj.ciphertext !== "string" || obj.ciphertext.length > MAX_BYTES ||
      !/^[A-Za-z0-9_=-]{40,}$/.test(obj.ciphertext)) return json({ error: "invalid" }, 400);
  // A conditional write stops overlapping deployments and concurrent requests
  // from accepting the same half-hour, or reverting someone else's /stop.
  const change = await env.DB.prepare(
    "UPDATE state SET revision=revision+1, ciphertext=? WHERE id=1 AND revision=? AND client_hash=?"
  ).bind(obj.ciphertext, obj.revision, row.client_hash).run();
  if (change.meta.changes !== 1) return json({ error: "conflict" }, 409);
  return json({ revision: obj.revision + 1 });
}

async function dispatch(env, kind, start) {
  await env.DB.prepare(
    "INSERT OR REPLACE INTO heartbeat(kind,started,result) VALUES(?,?,'running')"
  ).bind(kind, start).run();
  let result = "failed", slot = null;
  // A sleeping web service can take over a minute to accept its first
  // request. The Render-side claim makes transport retries idempotent.
  const delays = [8000, 16000, 32000, 40000];
  for (let attempt = 0; attempt <= delays.length; attempt++) {
    try {
      await pair(env);
      const reply = await render(env, "/internal/scan", "POST");
      if (reply.symbol !== "EUR/USD OTC" || !Number.isSafeInteger(reply.slot) ||
          !["checked", "duplicate", "paused"].includes(reply.result)) throw Error("invalid_reply");
      result = reply.result;
      slot = reply.slot;
      break;
    } catch (e) {
      result = /^(render_\d{3}|invalid_reply|not_configured|pair_failed|transport_error|fetch_error|not_json|json_parse_error)$/.test(e.message)
        ? e.message : "network_error";
      if (result === "not_configured" || result === "render_403" || attempt === delays.length ||
          now() - start > 180) break;
      await new Promise(resolve => setTimeout(resolve, delays[attempt]));
    }
  }
  await env.DB.prepare(
    "UPDATE heartbeat SET finished=?, result=?, slot=? WHERE kind=? AND started=?"
  ).bind(now(), result, slot, kind, start).run();
  return { ok: slot !== null, result, slot };
}

export default {
  async fetch(req, env) {
    try {
      const path = new URL(req.url).pathname;
      const auth = req.headers.get("Authorization") || "";
      const key = auth.startsWith("Bearer ") ? auth.slice(7) : "";
      if (path === "/state") return await snapshot(req, env, key);
      if (path === "/run" && req.method === "POST" && equal(key, env.SCAN_SECRET)) {
        const outcome = await dispatch(env, "manual", now());
        return json(outcome, outcome.ok ? 200 : 503);
      }
      return deny();
    } catch {
      return json({ error: "clock_unavailable" }, 503);
    }
  },
  async scheduled(event, env) {
    const outcome = await dispatch(env, "scheduled", Math.floor(event.scheduledTime / 1000));
    if (!outcome.ok) throw Error(outcome.result);
  }
};
