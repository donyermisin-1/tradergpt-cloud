# TraderGPT · EUR/USD OTC

A personal Telegram research bot on Render. It never logs in to a broker, handles money, or places orders. It does not use the old desktop relay, pixel model or a training process.

## Operation

- Send `/start` in a private Telegram chat once. Use `/signals` to check the result, `/stop` to pause or `/delete` to delete the subscription. The guest Mini App is read-only.
- A Cloudflare Worker calls the fixed Render service at :01 and :31 UTC. It wakes a sleeping web service **to do a scan**, not to simulate always-on traffic. The laptop and browser can stay off. Cold starts, free-tier limits and data-provider availability can cause delays or missed checks.
- Render verifies the single-instrument OTCFeed quality and freshness status for **po.EURUSD_otc**. It requests just that Pocket Option instrument, using the [documented short public preview](https://otcfeed.com/docs) or an optional server-side `OTCFEED_API_KEY`. It does not use the live stream. At most one candle request per half hour (48 per UTC day), plus the separate public data-quality check. The provider can restrict or withdraw preview access. A 401/403 blocks further feed calls until the credential changes. A 429 respects Retry-After or pauses until the next UTC day. No raw feed is republished.
- Each check needs a recent update, a current interval and 12 consecutive completed 30m candles. It ignores the forming candle price. Missing, stale, invalid, throttled or wrong-market data produces WAIT. Late scans beyond five minutes after a bar closes are discarded. No forex fallback, replay or synthesized ticks.
- The untrained trend rule compares the 4- and 12-bar average close, three-bar momentum and candle direction. It filters weak bodies, flat markets and outlier ranges. A direction expires at the next half hour. This is not a validated win probability or a trading recommendation.
- `/health` distinguishes process availability (`ok`) from a verified webhook, storage and valid current check (`ready`). A valid WAIT is normal. The recent-check counters summarize the last 48 completed checks since this diagnostic was added. A gap can suppress signals until 12 full bars are available again. Telegram counts only accepted alert messages, not trading outcomes. If the service is asleep, requests can take time.

## Reading a signal

- **Signals** shows the current interval, its expiry or the next check, and the most recent signal even on WAIT. **History** separates signals from all checks. The public read-only view contains sanitized check metadata, never raw candles, subscriber identities or individual deliveries. Up to 48 completed checks and the latest directional check are retained. Earlier category-only records have no recoverable sign unless they match the stored evaluation exactly.
- **Always on Top** can keep a compact bar visible across Mini App tabs on the current device. In a private chat, `/pin` or the explicit chat option sends and pins one bot-owned message, then edits that same message after checks, including WAIT. Telegram may refuse a pin. A missed scan can leave the old text in place; always check the timestamp. `/unpin` stops updates; disabling alerts or deleting the subscription also stops the card and requests removal of that specific pin.
- On supported desktop browsers the floating window uses Document Picture-in-Picture, only after a click. Telegram cannot be assumed to allow an OS overlay. The external browser link opens a public page without Telegram launch data. Keep the parent tab open. The display suppresses old directions on expiry, failed refresh or loss of freshness.
- `/history` lists recent signals. `/test` or **Send test alert** asks for one clearly labeled private message, at most once per minute per account. It does not subscribe the user or count toward directional delivery totals. Accepted means Telegram returned a message ID, not that anyone saw it. On a stale Telegram session the Mini App continues read-only; close and reopen it in the bot to manage alerts.
- The Mini App verifies signed, unexpired Telegram launch data for account changes, test sends and pin requests. Personal status is returned only to the requesting account. Test and pin requests are reserved in encrypted state before contacting Telegram. All timestamps are UTC.

## Deployment

Use Python 3.11+ with `pip install -r requirements.txt` and `uvicorn app:app --host 0.0.0.0 --port $PORT`. Run `python -m unittest -v test_cloud` and `node --test clock/worker.test.mjs miniapp.test.mjs` (Node 24+) for network-free tests.

1. Use a private copy of `clock/wrangler.example.toml`, supply a dedicated D1 binding and execute `clock/schema.sql`. Deploy the Worker and set its `SCAN_SECRET` to a cryptographically random 32-byte value encoded as 64 lowercase hex characters via Wrangler secret input. Never commit that value.
2. For a different deployment update both fixed origins (`clock/worker.mjs`, `deployment.py`) and put only the SHA-256 verifier of the exact ASCII secret in `deployment.py`. The Worker sends the credential only to the fixed Render origin, without redirects.
3. Configure `TELEGRAM_BOT_TOKEN` on Render. Optional `TELEGRAM_CHAT_IDS` is a comma-separated allowlist; it does not subscribe anyone. Telegram webhooks are registered automatically with a secret header. There is no public webhook-registration endpoint.
4. The first scheduled dispatch pairs with the Render deployment over HTTPS. For an initial manual dispatch, POST to the Worker's `/run` using the secret as a Bearer credential. This also obeys the same once-per-slot limit. D1 stores a one-way pin and revisioned encrypted state, not plaintext chat IDs or the Telegram token. A separate heartbeat records scheduled and manual run status.
5. State access, encryption and webhook keys use independent, purpose-separated HMAC derivations from the Render-only bot token. Back up securely and plan a controlled state migration **before** token rotation. A changed key or corrupt snapshot fails closed; it is not silently overwritten. The slot is claimed before data access and delivery, favoring a missed alert over a duplicate if the process fails.

Never include secrets, personal data, local state, keys, or the actual Wrangler configuration in Git. Third-party data and free infrastructure are provided as available, not guaranteed. No financial advice.
