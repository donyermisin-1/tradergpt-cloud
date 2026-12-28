# TraderGPT · EUR/USD OTC · 5s

A Telegram Mini App with a single on-demand scanner on Render. No desktop program, browser extension, login to Pocket Option, broker session, order execution, model training or separate user-facing website. Only **Pocket Option EUR/USD OTC** is supported.

## Use it

1. Open [@dony_tradergpt_bot](https://t.me/dony_tradergpt_bot) in a private Telegram chat and tap **Scan 5s** (or send /start and tap **Open 5s scanner**). A previously open Mini App may need to be closed and reopened after an update.
2. The first active viewer starts sampling immediately. After collecting five seconds of prices, fresh observations are scored continuously, including while a call is visible. **Scanning** means no new qualifying direction. **No data** means no reliable feed, not a trading signal.
3. Each HIGHER / LOWER call covers **5,000 ms from issue**, not from when you see it. Check the displayed UTC window. A delayed or disconnected feed clears the arrow. Tap **Last signal** or **History** to review a call marked Live or Past. Past calls aren't trade instructions.
4. **Always on Top** tries document or video picture-in-picture within Telegram if supported. The video fallback draws just the signal locally on a canvas; it does not capture the screen. Telegram cannot force a system overlay. The in-app pin stays above the other Mini App sections. The chat pin edits one bot-owned private message during an active session. Telegram can refuse a pin or delay an edit.
5. **Banners** or /watch optionally starts five minutes of Telegram notifications, even after switching apps. No more than one notification per 15 seconds; late calls are skipped. Telegram and OS notification settings apply. /quiet stops them immediately. Viewing the scanner, previous alert preferences and /start do not opt you into these fast notifications. /pin and /unpin manage the private card; /stop disables both; /delete removes saved settings. /test requests one labeled test, limited to one per minute.

## Market data and timing

- One shared Render sampler for all signed viewers. Short leases end on disconnect or timeout. An explicit temporary banner session counts as active use. With no active viewers or banner sessions the feed closes and its price window is cleared. The legacy clock endpoint only accepts a health heartbeat; it cannot trigger a scan.
- Default source: the [documented OTCFeed preview](https://otcfeed.com/docs) for po.EURUSD_otc. It samples the changing **close of the currently forming minute** approximately every 1.6 s and checks the single-instrument quality watermark every other sample. It does not wait for a candle to close. This is a sampled, third-party price series, not individual broker ticks or guaranteed execution prices. The observation clock is Render receipt time. Preview access, quotas and availability can change.
- The provider request budget is shared and capped below 60 requests per rolling minute. A 429 honors Retry-After, remaining-day/reset headers are respected, and a 401/403 blocks further calls with that credential. Errors, stale prices, missing intervals, wrong markets and sandbox data cannot produce a live direction. No snapshots from other instruments, synthetic ticks, broker cookies or external relay.
- The rolling window uses the most recent real observation at or before the left boundary as its baseline. It scores changes inside the last five seconds. Two or more nonzero changes, two-thirds direction agreement, a matching latest move, net movement at least half the traveled distance and no isolated jump are required. One call at a time, no extending an issued call. This is an experimental heuristic, not a probability. No verified win rate. Demo use only; binary options can lose your entire stake.
- Only signal metadata, recent movement directions and timestamps reach authenticated clients. No raw prices are shared. The last 48 calls are in Render memory and reset on restart. Earlier long-interval alerts and subscriptions are not mixed into these signals.

## Deployment

Use Python 3.11+ and one Uvicorn worker. Install with `pip install -r requirements.txt`; start with `uvicorn app:app --host 0.0.0.0 --port $PORT`. Set TELEGRAM_BOT_TOKEN in Render. TELEGRAM_CHAT_IDS is an optional comma-separated private allowlist. PUBLIC_URL in deployment.py must match the Telegram Mini App and production WebSocket origin. The bot configures its own webhook, command list and menu button.

OTCFEED_API_KEY is optional and must stay on the server. Use only a plan suitable for your request budget. Set OTCFEED_STREAM=1 **only with licensed stream access** for the Pocket Option instrument; that mode reads the documented one-symbol server-sent event stream instead of polling. It never switches to an anonymous feed after denial.

The signed Mini App uses a same-origin secure WebSocket with an authenticated HTTPS long-poll fallback. Telegram launch data is checked on the server and never placed in a request URL or local storage. A browser without Telegram launch data sees only a link to the bot. GET /health distinguishes the deployment, scanner phase, readiness and feed status. It does not expose user details or directions and cannot start the sampler.

The existing Cloudflare Worker stores encrypted settings for optional Telegram controls and can send an inert health heartbeat. Neither a separate clock nor a database read is required for live analysis. For a new settings store, configure a dedicated D1 binding from clock/schema.sql and clock/wrangler.example.toml, the fixed origins, a new random SCAN_SECRET in Worker secrets, and only its SHA-256 verifier in deployment.py. Preserve the token and storage keys across deployments; plan an encrypted state migration before rotating the bot token. Never publish environment files, Telegram data, secrets or logs.

## Tests

```sh
python -m unittest -v test_cloud
node --test miniapp.test.mjs clock/worker.test.mjs
```

Tests run against local fixtures, not a broker or a live Telegram account. They cover freshness, timing, feed limits, session isolation, signed launch validation, storage integrity, per-user banner consent, pin ownership, expiry, reconnects and overlay fallbacks.
