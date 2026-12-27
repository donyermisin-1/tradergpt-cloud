"""Network-free system tests. Never contact a live bot or broker."""
import asyncio
import copy
import hashlib
import hmac
import json
import unittest
from urllib.parse import urlencode
from unittest.mock import patch

from fastapi.testclient import TestClient
import httpx

import app
from activity import card_text, current, history, profile
from bot import Bot, validate_init_data
from deployment import CLOCK_URL, PUBLIC_URL
import market
from vault import StorageError

TOKEN = "test-only"
SLOT = 1798322400
NOW = SLOT + 70
CHAT = "31415926"
AUTH = "not-a-production-secret"


def bars(direction=1, slot=SLOT):
    data = []
    for i in range(13):
        o = 1.1 + direction * i * .0005
        c = o + direction * .00045
        data.append(dict(time=slot - (12 - i) * 1800, open=o, close=c, high=max(o, c) + .0001,
                         low=min(o, c) - .0001, complete=i != 12, forming=i == 12))
    return dict(ok=True, market="otc", broker="pocketoption", symbol=market.INSTRUMENT,
                tf="30m", tier="preview", candles=data, login_required=True)


def status(now=NOW):
    return dict(ok=True, symbol=market.INSTRUMENT, broker=market.BROKER, status="LIVE", updated=now - 1)


def auth(now=NOW):
    fields = dict(user=json.dumps({"id": int(CHAT), "first_name": "Test"}), auth_date=str(now))
    check = "\n".join(f"{k}={v}" for k, v in sorted(fields.items()))
    secret = hmac.digest(b"WebAppData", TOKEN.encode(), "sha256")
    fields["hash"] = hmac.digest(secret, check.encode(), "sha256").hex()
    return urlencode(fields)


def message(text="/start", uid=1):
    return {"update_id": uid, "message": {"text": text, "from": {"id": int(CHAT)},
            "chat": {"type": "private", "id": int(CHAT)}}}


class Services:
    def __init__(self):
        self.doc = {"revision": 0, "ciphertext": None}
        self.now = NOW
        self.posted = []
        self.candle_requests = 0
        self.direction = 1
        self.reject = False
        self.quota = False
        self.auth_error = False
        self.limited = False
        self.store_down = False
        self.errors = {}
        self.client = httpx.AsyncClient(transport=httpx.MockTransport(self.reply))

    def bot(self):
        return Bot(TOKEN, self.client, clock=lambda: self.now)

    def reply(self, req):
        def ok(data):
            return httpx.Response(200, json=data)

        if str(req.url) == CLOCK_URL + "/state":
            if self.store_down:
                return httpx.Response(503)
            if req.method == "PUT":
                data = json.loads(req.content)
                if data["revision"] != self.doc["revision"]:
                    return httpx.Response(409)
                self.doc = {**data, "revision": data["revision"] + 1}
            return ok(self.doc)
        if req.url.host == "otcfeed.com":
            assert req.url.params["symbol"] == "po.EURUSD_otc"
            assert req.url.params["broker"] == "pocketoption"
            if req.url.path == "/v1/quality":
                assert "authorization" not in req.headers
                return ok(status(self.now))
            assert req.url.path == "/v1/candles" and req.url.params["tf"] == "30m"
            self.candle_requests += 1
            if self.quota:
                return httpx.Response(429)
            if self.auth_error:
                return httpx.Response(403)
            return ok(bars(self.direction, market.bucket(self.now)))
        if req.url.host == "api.telegram.org":
            body = json.loads(req.content)
            method = req.url.path.split("/")[-1]
            self.posted.append((method, body))
            if method in self.errors:
                code, reason = self.errors[method]
                return httpx.Response(code, json={"ok": False, "description": reason})
            if req.url.path.endswith("sendMessage"):
                if self.reject:
                    return httpx.Response(403, json={"ok": False})
                if self.limited:
                    self.limited = False
                    return httpx.Response(429, json={"ok":False, "parameters":{"retry_after": 2}})
                return ok({"ok": True, "result": {"message_id": 11}})
            if req.url.path.endswith("getMe"):
                return ok({"ok": True, "result": {"username": "TestBot"}})
            if req.url.path.endswith("getWebhookInfo"):
                return ok({"ok": True, "result": {"url": PUBLIC_URL + "/telegram/webhook"}})
            return ok({"ok": True, "result": True})
        raise AssertionError("Unexpected network request")


class DataTests(unittest.TestCase):
    def test_directions_and_wait(self):
        for d in (1, -1, 0):
            with self.subTest(d=d):
                self.assertEqual(market.evaluate(market.closed_bars(bars(d), SLOT))[0], d)

    def test_strict_instrument(self):
        for variation in [{"broker": "another"}, {"symbol": "EURUSD_otc"}, {"symbol": "fx.EURUSD"},
                          {"market": "regular"}, {"tf": "1m"}, {"sandbox": True},
                          {"payout": {"active": False}}, {"locked": True}, {"tier": "test"}]:
            with self.subTest(v=variation), self.assertRaises(market.NoData):
                market.closed_bars({**bars(), **variation}, SLOT)

    def test_stale_gap_nan_and_incomplete(self):
        for patch_row in [{"time": SLOT}, {"complete": False}, {"high": 0.0}, {"open": True},
                          {"close": float("nan")}, {"low": float("inf")}, {"close": "1.1"}]:
            data = bars()
            data["candles"][-2].update(patch_row)
            with self.assertRaises(market.NoData):
                market.closed_bars(data, SLOT)

    def test_forming_never_scored(self):
        data = bars()
        data["candles"][-1]["close"] = 0.01
        self.assertEqual(market.evaluate(market.closed_bars(data, SLOT))[0], 1)
        data["candles"].pop()
        with self.assertRaises(market.NoData):
            market.closed_bars(data, SLOT)

    def test_freshness(self):
        for s in [status(NOW - 40), status(NOW + 20), {"ok": True, "symbols": []},
                  {**status(), "broker": "another"}, {**status(), "symbol": "EURUSD_otc"},
                  {**status(), "sandbox": True}, {**status(), "status": "CLOSED"}]:
            with self.assertRaises(market.NoData):
                market.live_status(s, NOW)

    def test_miniapp_authentication(self):
        self.assertEqual(validate_init_data(auth(), TOKEN, NOW)["id"], int(CHAT))
        for raw in [auth(NOW - 3601), auth(NOW + 31), auth() + "&auth_date=42", auth() + "0", "x", ""]:
            self.assertIsNone(validate_init_data(raw, TOKEN, NOW))


class BotTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.net = Services()
        self.bot = self.net.bot()

    async def asyncTearDown(self):
        await self.net.client.aclose()

    async def test_resubscribe_not_required_on_restart(self):
        await self.bot.receive(message())
        self.assertNotIn(CHAT, self.net.doc["ciphertext"])
        self.assertNotIn("enabled", self.net.doc["ciphertext"])
        fresh = self.net.bot()
        await fresh.run()
        self.assertEqual(fresh.vault.state["users"][CHAT]["received"], 1)
        self.assertEqual(fresh.vault.state["sent"], 1)
        self.assertIn("HIGHER", self.net.posted[-1][1]["text"])
        self.assertEqual(current(fresh.vault.state, SLOT + 1800)["side"], 0)

    async def test_idempotent_and_concurrent(self):
        await self.bot.receive(message())
        await self.bot.receive(message())
        cold = self.net.bot()
        await cold.vault.read()
        result = await asyncio.gather(self.bot.run(), cold.run(), self.bot.run())
        self.assertEqual([r[0] for r in result].count("checked"), 1)
        self.assertEqual(self.net.candle_requests, 1)
        self.assertEqual(len(self.net.posted), 2)

    async def test_stop_cannot_be_undone_by_stale_instance(self):
        await self.bot.receive(message())
        other = self.net.bot()
        await other.receive(message("/stop", 2))
        await self.bot.run()
        self.assertFalse(self.bot.vault.state["users"][CHAT]["enabled"])
        self.assertEqual(self.bot.vault.state["sent"], 0)

    async def test_failed_delivery_not_counted(self):
        await self.bot.receive(message())
        self.net.reject = True
        await self.bot.run()
        s = self.bot.vault.state
        self.assertEqual(s["sent"], 0)
        self.assertEqual(s["users"][CHAT]["received"], 0)
        self.assertFalse(s["users"][CHAT]["enabled"])
        self.assertEqual(s["failed"], 1)

    async def test_wait_silent(self):
        await self.bot.receive(message())
        self.net.direction = 0
        await self.bot.run()
        self.assertEqual(len(self.net.posted), 1)
        self.assertEqual(self.bot.vault.state["signals"], 0)

    async def test_expired_or_quota_no_retry(self):
        self.net.now = SLOT + 450
        await self.bot.run()
        self.assertEqual(self.net.candle_requests, 0)
        self.net.quota = True
        self.net.now = NOW + 1800
        await self.bot.run()
        self.net.now += 1800
        self.assertEqual((await self.bot.run())[0], "paused")
        self.assertEqual(self.net.candle_requests, 1)

    async def test_credential_denial_blocks_future_retries(self):
        self.net.auth_error = True
        await self.bot.run()
        self.net.now += 1800
        self.assertEqual((await self.net.bot().run())[0], "paused")
        self.assertEqual(self.net.candle_requests, 1)
        self.net.now += 1800
        self.net.auth_error = False
        changed = Bot(TOKEN, self.net.client, api_key="new-test-key", clock=lambda: self.net.now)
        self.assertEqual((await changed.run())[0], "checked")
        self.assertEqual(self.net.candle_requests, 2)

    async def test_telegram_throttle_retries_only_after_explicit_rejection(self):
        await self.bot.receive(message())
        self.net.limited = True
        with patch("bot.asyncio.sleep") as pause:
            await self.bot.run()
            pause.assert_awaited_once_with(2)
        self.assertEqual(self.bot.vault.state["sent"], 1)
        self.assertEqual(self.bot.vault.state["failed"], 0)
        self.assertEqual(len(self.net.posted), 3)

    async def test_invalid_and_expired_are_never_directional(self):
        self.net.now = SLOT + 500
        await self.bot.run()
        s = self.bot.vault.state
        self.assertEqual(s["recent"][0]["result"], "Outside the fresh scan window")
        self.assertFalse(current(s, SLOT + 2200)["valid"])
        self.assertEqual(current(s, SLOT + 2200)["reason"], "No fresh check this interval")

    async def test_only_explicit_private_subscription_and_delete(self):
        group = message()
        group["message"]["chat"]["type"] = "group"
        await self.bot.receive(group)
        self.assertFalse(self.bot.vault.state["users"])
        await self.bot.receive(message("/signals", 2))
        self.assertFalse(self.bot.vault.state["users"])
        await self.bot.receive(message("/start otc", 3))
        self.assertTrue(self.bot.vault.state["users"][CHAT]["enabled"])
        await self.bot.receive(message("/delete", 4))
        self.assertFalse(self.bot.vault.state["users"])

    async def test_rollup_is_bounded_across_multiple_days(self):
        for i in range(50):
            await self.bot.run()
            self.net.now += 1800
        s = self.bot.vault.state
        self.assertEqual(len(s["recent"]), 48)
        self.assertEqual(s["checks"], 50)
        self.assertEqual(s["evaluations"], 50)
        self.assertEqual(s["recent"][0]["slot"], SLOT + 3600)
        self.assertEqual(set(s["recent"][0].keys()), {"slot", "checked_at", "result", "side", "reason"})

    async def test_corrupt_state_does_not_get_reset(self):
        await self.bot.receive(message())
        self.net.doc["ciphertext"] += "x"
        self.net.doc["ciphertext"] = "xxxx" + self.net.doc["ciphertext"][4:]
        before = copy.deepcopy(self.net.doc)
        with self.assertRaises(StorageError):
            await self.net.bot().run()
        self.assertEqual(before, self.net.doc)
        self.assertEqual(self.net.candle_requests, 0)

    async def test_storage_unavailable_blocks_feed(self):
        self.net.store_down = True
        with self.assertRaises(StorageError):
            await self.bot.run()
        self.assertEqual(self.net.candle_requests, 0)

    async def test_history_newest_first_and_expired_is_not_live(self):
        await self.bot.receive(message())
        for direction in (1, -1, 0):
            self.net.direction = direction
            await self.bot.run()
            self.net.now += 1800
        cold = self.net.bot()
        s = await cold.vault.read()
        rows, last = history(s)
        self.assertEqual([r["side"] for r in rows], [0, -1, 1])
        self.assertEqual(last, rows[1])
        self.assertEqual(last["expires"], SLOT + 3600)
        self.assertEqual(current(s, self.net.now)["side"], 0)
        self.assertIn("Expired", card_text(s, self.net.now))
        self.assertEqual(s["users"][CHAT]["delivery"]["status"], "accepted")
        self.assertEqual(s["users"][CHAT]["delivery"]["slot"], SLOT + 1800)
        await cold.receive(message("/history", 2))
        text = self.net.posted[-1][1]["text"]
        self.assertIn("2 signals in 3", text)
        self.assertIn("HIGHER", text)
        self.assertIn("LOWER", text)
        self.assertNotIn("close:", text)

    async def test_legacy_history_preserves_unknown_and_recovers_only_exact_match(self):
        await self.bot.run()
        def legacy(s):
            s.pop("last_signal")
            s["recent"] = [{"slot": t, "checked_at": t + 70, "result": "directional"}
                           for t in (SLOT - 1800, SLOT)]
        await self.bot.vault.change(legacy)
        rows, _ = history(self.bot.vault.state)
        self.assertIsNone(rows[1]["side"])
        self.assertTrue(rows[1]["directional"])
        self.assertEqual(rows[0]["side"], 1)
        self.net.now += 1800
        self.net.direction = 0
        await self.bot.run()
        rows, last = history(self.bot.vault.state)
        self.assertEqual(last["side"], 1)
        self.assertIsNone(rows[-1]["side"])
        self.assertEqual(last["checked_at"], NOW)

    async def test_last_direction_survives_rolling_wait_window(self):
        await self.bot.run()
        self.net.direction = 0
        for i in range(48):
            self.net.now += 1800
            await self.bot.run()
        rows, last = history(self.bot.vault.state)
        self.assertFalse(any(r["directional"] for r in rows))
        self.assertEqual(last["slot"], SLOT)

    async def test_test_alert_atomic_across_instances_not_counted_or_subscribed(self):
        other = self.net.bot()
        await other.vault.read()
        results = await asyncio.gather(self.bot.test_alert(CHAT), other.test_alert(CHAT))
        self.assertEqual(sum(ok for ok, _ in results), 1)
        self.assertEqual(len(self.net.posted), 1)
        self.assertIn("not a trading signal", self.net.posted[0][1]["text"])
        state = await self.bot.vault.read(force=True)
        self.assertFalse(state["users"][CHAT]["enabled"])
        self.assertEqual(state["users"][CHAT]["test"]["status"], "accepted")
        self.assertEqual((state["sent"], state["failed"], state["signals"]), (0, 0, 0))
        self.net.now += 60
        await self.bot.receive(message("/test", 2))
        await self.bot.receive(message("/test", 2))
        self.assertEqual(len(self.net.posted), 2)

    async def test_test_rejected_or_unconfirmed(self):
        await self.bot.receive(message())
        self.net.errors["sendMessage"] = (500, "failure")
        self.assertFalse((await self.bot.test_alert(CHAT))[0])
        u = self.bot.vault.state["users"][CHAT]
        self.assertEqual(u["test"]["status"], "unconfirmed")
        self.assertTrue(u["enabled"])
        self.net.errors.clear()
        self.net.now += 61
        self.net.reject = True
        self.assertFalse((await self.bot.test_alert(CHAT))[0])
        u = self.bot.vault.state["users"][CHAT]
        self.assertEqual(u["test"]["status"], "blocked")
        self.assertFalse(u["enabled"])

    async def test_chat_card_silent_refresh_wait_direction_and_end(self):
        await self.bot.receive(message("/pin"))
        await self.bot.receive(message("/pin", 2))
        self.assertEqual(sum(m == "pinChatMessage" for m, _ in self.net.posted), 1)
        self.assertEqual(self.net.posted[1], ("pinChatMessage",
                         {"chat_id": CHAT, "message_id": 11, "disable_notification": True}))
        self.net.posted.clear()
        self.net.direction = 0
        await self.bot.run()
        self.net.now += 1800
        self.net.direction = -1
        await self.net.bot().run()
        self.assertEqual([m for m, _ in self.net.posted], ["editMessageText", "editMessageText"])
        self.assertIn("WAIT", self.net.posted[0][1]["text"])
        self.assertIn("LOWER", self.net.posted[1][1]["text"])
        self.assertIn("Ends", self.net.posted[1][1]["text"])
        self.assertEqual(self.net.posted[1][1]["message_id"], 11)
        await self.bot.receive(message("/unpin", 3))
        self.assertEqual(self.net.posted[-2], ("unpinChatMessage", {"chat_id": CHAT, "message_id": 11}))
        self.net.posted.clear()
        self.net.now += 1800
        await self.bot.run()
        self.assertEqual(self.net.posted, [])

    async def test_stop_delete_unpin_only_owned_card(self):
        await self.bot.receive(message("/start"))
        await self.bot.receive(message("/stop", 2))
        self.assertNotIn("unpinChatMessage", [m for m, _ in self.net.posted])
        await self.bot.set_pin(CHAT, True)
        await self.bot.receive(message("/stop", 3))
        self.net.now += 20
        await self.bot.set_pin(CHAT, True)
        await self.bot.receive(message("/delete", 4))
        unpins = [body for m, body in self.net.posted if m == "unpinChatMessage"]
        self.assertEqual(unpins, [{"chat_id": CHAT, "message_id": 11}] * 2)
        self.assertNotIn(CHAT, self.bot.vault.state["users"])

    async def test_pin_failure_and_deleted_card(self):
        self.net.errors["pinChatMessage"] = (400, "pin rejected")
        self.assertFalse((await self.bot.set_pin(CHAT, True))[0])
        self.assertNotIn("pin_id", self.bot.vault.state["users"][CHAT])
        self.net.errors.clear()
        self.net.now += 20
        self.assertTrue((await self.bot.set_pin(CHAT, True))[0])
        self.net.errors["editMessageText"] = (400, "Bad Request: message is not modified")
        await self.bot.refresh_pins()
        self.assertEqual(self.bot.vault.state["users"][CHAT]["pin_status"], "active")
        self.net.errors["editMessageText"] = (400, "message to edit not found")
        await self.bot.refresh_pins()
        self.assertNotIn("pin_id", self.bot.vault.state["users"][CHAT])
        self.assertEqual(self.bot.vault.state["users"][CHAT]["pin_status"], "missing")

    async def test_throttled_edit_does_not_update_after_user_unpins(self):
        await self.bot.set_pin(CHAT, True)
        other = self.net.bot()
        original = self.bot.telegram
        attempts = 0

        async def limited(method, **params):
            nonlocal attempts
            if method == "editMessageText":
                attempts += 1
                await other.set_pin(CHAT, False)
                return {"ok": False, "code": 429, "retry_after": 1}
            return await original(method, **params)

        with patch.object(self.bot, "telegram", limited), patch("bot.asyncio.sleep"):
            await self.bot.refresh_pins()
        self.assertEqual(attempts, 1)
        self.assertNotIn("pin_id", self.bot.vault.state["users"][CHAT])

    async def test_concurrent_delete_cannot_resurrect_pin(self):
        other = self.net.bot()
        original = self.bot.telegram
        async def race(method, **options):
            if method == "pinChatMessage":
                await other.receive(message("/delete", 55))
            return await original(method, **options)
        with patch.object(self.bot, "telegram", race):
            self.assertFalse((await self.bot.set_pin(CHAT, True))[0])
        self.assertNotIn(CHAT, self.bot.vault.state["users"])
        self.assertEqual(self.net.posted[-1], ("unpinChatMessage", {"chat_id": CHAT, "message_id": 11}))

    async def test_pending_states_expire(self):
        pending = {"enabled": False, "joined": None, "received": 0, "pin_pending": NOW, "pin_id": 11,
                   "test": {"status": "pending", "at": NOW}}
        u = profile(pending, "Test", NOW + 61)
        self.assertFalse(u["pinned"])
        self.assertEqual(u["pin_status"], "unconfirmed")
        self.assertEqual(u["test"]["status"], "unconfirmed")

    async def test_webhook_setup(self):
        await self.bot.setup()
        self.assertTrue(self.bot.webhook_ok and self.bot.menu_ok)
        self.assertEqual(self.net.posted[0][1]["secret_token"], self.bot.webhook_key)
        self.assertNotEqual(self.bot.webhook_key, TOKEN)


class ApiTests(unittest.TestCase):
    def setUp(self):
        self.net = Services()
        self.bot = self.net.bot()
        # Use the ASGI API without entering production lifespan.
        app.app.state.bot = self.bot
        self.client = TestClient(app.app)

    def tearDown(self):
        self.client.close()
        asyncio.run(self.net.client.aclose())

    def test_no_external_mutation(self):
        for route in ("/internal/scan", "/telegram/webhook"):
            self.assertEqual(self.client.post(route, json=message()).status_code, 403)
        self.assertEqual(self.client.get("/internal/pair").status_code, 403)
        self.assertEqual(self.client.post("/v1/signal", json={}).status_code, 410)
        self.assertEqual(self.client.get("/telegram/set_webhook").status_code, 404)
        self.assertEqual(self.client.post("/api/settings", json={"enabled": True}).status_code, 401)
        self.assertTrue(self.client.post("/api/me", json={}).json()["read_only"])
        self.assertFalse(self.bot.vault.state["users"])

    def test_real_api_shape(self):
        headers = {"X-Telegram-Bot-Api-Secret-Token": self.bot.webhook_key}
        self.assertTrue(self.client.post("/telegram/webhook", headers=headers, json=message()).json()["ok"])
        with patch.object(app, "SCAN_SHA256", hashlib.sha256(AUTH.encode()).hexdigest()):
            headers = {"Authorization": "Bearer " + AUTH}
            self.assertEqual(self.client.get("/internal/pair", headers=headers).json()["client_hash"],
                             self.bot.vault.client_hash)
            self.assertEqual(self.client.post("/internal/scan", headers=headers).json()["result"], "checked")
        s = self.client.get("/health").json()
        self.assertEqual(s["symbol"], "EUR/USD OTC")
        self.assertEqual(s["evaluation"]["side"], 1)
        self.assertNotIn(CHAT, json.dumps(s))
        body = {"initData": auth(), "enabled": False}
        self.assertEqual(self.client.post("/api/settings", json={**body, "symbols": []}).status_code, 422)
        self.assertFalse(self.client.post("/api/settings", json=body).json()["user"]["enabled"])
        self.assertFalse(self.client.post("/api/me", json={"initData": auth()}).json()["user"]["enabled"])

    def test_private_controls_never_accept_guest_expired_or_foreign_chat(self):
        for path, params in (("/api/test", {}), ("/api/pin", {"enabled": True})):
            for init in ("", auth(NOW - 3601), "invalid"):
                self.assertEqual(self.client.post(path, json=dict(params, initData=init)).status_code, 401)
            bad = dict(params, initData=auth(), chat_id="someone_else")
            self.assertEqual(self.client.post(path, json=bad).status_code, 422)
            self.bot.allowed = {"1"}
            self.assertEqual(self.client.post(path, json=dict(params, initData=auth())).status_code, 403)
            self.bot.allowed = set()
        self.assertEqual(self.client.post("/api/pin", json={"initData": auth(), "enabled": "1"}).status_code, 422)
        self.assertFalse(self.bot.vault.state["users"])
        self.assertFalse(self.net.posted)

    def test_miniapp_pin_test_history_and_guest_privacy(self):
        body = {"initData": auth()}
        user = self.client.post("/api/pin", json=dict(body, enabled=True)).json()["user"]
        self.assertTrue(user["pinned"])
        self.assertNotIn("pin_id", user)
        self.assertNotIn("chat", user)
        self.assertTrue(self.client.post("/api/test", json=body).json()["ok"])
        self.assertFalse(self.client.post("/api/test", json=body).json()["ok"])
        asyncio.run(self.bot.run())
        own = self.client.post("/api/me", json=body).json()
        self.assertEqual(own["user"]["test"]["status"], "accepted")
        guest = self.client.post("/api/me", json={}).json()
        self.assertEqual(guest["last_signal"]["side"], 1)
        self.assertEqual(len(guest["history"]), 1)
        self.assertNotIn(CHAT, json.dumps(guest))
        self.assertNotIn("pin_id", json.dumps(guest))
        self.assertIsNone(guest["user"]["test"])
        self.assertFalse(guest["user"]["pinned"])
        self.assertNotIn("history", self.client.get("/health").json())
        user = self.client.post("/api/settings", json=dict(body, enabled=False)).json()["user"]
        self.assertFalse(user["pinned"])
        self.assertEqual(self.net.posted[-1][0], "unpinChatMessage")

    def test_pages(self):
        for path in ("/", "/app", "/static/app.js", "/static/style.css", "/terms", "/privacy"):
            self.assertEqual(self.client.get(path).status_code, 200)


if __name__ == "__main__":
    unittest.main()
