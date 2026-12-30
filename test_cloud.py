"""Network-free system tests. Never contact a live bot or broker."""
import asyncio
import copy
import hashlib
import hmac
import json
import threading
import unittest
from urllib.parse import urlencode
from unittest.mock import patch

from fastapi.testclient import TestClient
import httpx

import app
from activity import card_text, history_text, profile, score_text
from live import BANNER_GAP, PRESENCE_SECONDS, WATCH_SECONDS, Live
from starlette.websockets import WebSocketDisconnect
from bot import Bot, validate_init_data
from deployment import CLOCK_URL, PUBLIC_URL
import market
import journal
from vault import StorageError

TOKEN = "test-only"
SLOT = 1798322400
NOW = SLOT + 70
CHAT = "31415926"
AUTH = "not-a-production-secret"


def price(now=NOW):
    row = dict(time=int(now // 60) * 60, open=1.1, close=1.10002,
               high=1.10003, low=1.1, complete=False, forming=True)
    return dict(ok=True, market="otc", broker="pocketoption", symbol=market.INSTRUMENT, tf="1m",
                tier="preview", candles=[row], login_required=True)


def point(ms, value=0, verified=None):
    return market.Sample(ms, 1100000 + value * 10, ms if verified is None else verified)


def move(window, direction=1, end=NOW * 1000):
    for i in range(6):
        window.accept(point(end - 5000 + i * 1000, direction * i))
    return window.view(end)


def status(now=NOW):
    return dict(ok=True, symbol=market.INSTRUMENT, broker=market.BROKER, status="LIVE", updated=now - 1)


def auth(now=NOW, chat=CHAT):
    fields = dict(user=json.dumps({"id": int(chat), "first_name": "Test"}), auth_date=str(now))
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
            assert req.url.path == "/v1/candles" and req.url.params["tf"] == "1m"
            self.candle_requests += 1
            if self.quota:
                return httpx.Response(429)
            if self.auth_error:
                return httpx.Response(403)
            return ok(price(self.now))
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
    def test_scoring_once_for_both_directions_including_a_new_call_at_expiry(self):
        end = NOW * 1000
        for side in (1, -1):
            for change, outcome in ((1, "win"), (-1, "loss"), (0, "tie")):
                with self.subTest(side=side, change=change):
                    w = market.Window()
                    original = move(w, side, end)["call"]
                    for i in range(1, 5):
                        w.accept(point(end + i*1000, side * (5+i*change)))
                        self.assertFalse(any(w.counts.values()))
                    self.assertIsNone(w.view(end+5000)["call"])
                    self.assertFalse(any(w.counts.values()))
                    w.accept(point(end+5000, side * (5+5*change)))
                    result = next(c for c in w.history if c["issued_ms"] == end)
                    self.assertEqual(result["result"], outcome)
                    self.assertEqual(result["offset_ms"], 0)
                    self.assertEqual(w.counts[market.RESULT_FIELDS[outcome]], 1)
                    self.assertEqual(sum(w.counts.values()), 1)
                    self.assertNotIn("result", original)
                    self.assertEqual(w.signals, 2 if change else 1)
                    self.assertEqual(w.signals, sum(w.counts.values()) + bool(w.active))
                    self.assertEqual(set(result), {"issued_ms","expires_ms","side","reason","result","offset_ms"})

    def test_nearest_sample_chosen_by_time_not_price_never_before_bracket(self):
        end = NOW * 1000
        for early, late, outcome, offset in ((4800,6400,"win",-200), (3600,5150,"loss",150),
                                              (4200,5800,"win",-800), (4000,6000,"win",-1000),
                                              (3900,6100,"skipped",None)):
            with self.subTest(early=early,late=late):
                w = market.Window()
                move(w)
                for t in [1600,3200,early]:
                    w.accept(point(end+t, 6))
                self.assertFalse(any(w.counts.values()))
                w.accept(point(end+late, 4))
                old = next(c for c in w.history if c["issued_ms"] == end)
                self.assertEqual((old["result"],old["offset_ms"]), (outcome,offset))
                self.assertEqual(sum(w.counts.values()),1)

    def test_interruption_bad_clock_and_stale_data_skip_without_fabricating_a_price(self):
        end = NOW * 1000
        for interrupt in ("leave", "gap", "reversal", "flat", "watermark"):
            with self.subTest(interrupt=interrupt):
                w = market.Window()
                move(w)
                if interrupt == "leave":
                    w.clear("idle","")
                elif interrupt == "gap":
                    w.accept(point(end+1600,6))
                    w.accept(point(end+3200,7))
                    w.accept(point(end+4800,8))
                    w.accept(point(end+7600,10))
                elif interrupt == "reversal":
                    w.accept(point(end-2, 10))
                elif interrupt == "flat":
                    w.accept(point(end+1600, 5, end))
                    w.accept(point(end+3200, 5, end))
                else:
                    w.accept(point(end+500, 15, end-1))
                w.clear("idle","")
                w.clear("idle","")
                self.assertEqual(w.counts, {"wins":0,"losses":0,"ties":0,"skipped":1})
                self.assertEqual(w.history[0]["result"], "skipped")
                self.assertIsNone(w.history[0]["offset_ms"])
                self.assertIsNone(w._entry)
                self.assertFalse(w.points)

    def test_aggregate_outlives_the_48_row_history_and_cleared_price_window(self):
        w = market.Window()
        for i in range(601):
            w.accept(point(NOW*1000+i*1000,i))
        self.assertEqual(w.counts["wins"],119)
        self.assertEqual(w.signals,120)
        w.clear("idle","")
        self.assertEqual(w.counts["skipped"],1)
        self.assertEqual(len(w.history),48)
        self.assertEqual(sum(w.counts.values()),w.signals)
        self.assertEqual(w.since_ms,NOW*1000+5000)

    def test_price_only_current_verified_pair(self):
        self.assertEqual(market.current_price(price(), NOW), 1100020)
        for variation in [{"broker":"quotex"}, {"symbol":"EURUSD_otc"}, {"symbol":"fx.EURUSD"},
                          {"market":"regular"}, {"tf":"5m"}, {"sandbox":True}, {"locked":True},
                          {"tier":"test"}, {"delayed":True}, {"payout":{"active":False}},
                          {"candles":[]}, {"ok":False}]:
            with self.subTest(variation), self.assertRaises(market.NoData):
                market.current_price({**price(), **variation}, NOW)

    def test_ignore_old_or_invalid_prices(self):
        for variation in [{"time":SLOT}, {"time":True}, {"complete":True}, {"forming":False},
                          {"low":0}, {"open":None}, {"high":1.05}, {"close":float("nan")},
                          {"low":float("inf")}, {"close":"1.1"}, {"open":True}]:
            data = price()
            data["candles"][0].update(variation)
            with self.subTest(variation), self.assertRaises(market.NoData):
                market.current_price(data, NOW)

    def test_freshness(self):
        for value in [status(NOW-8), status(NOW+3), {"ok":True,"symbols":[]},
                      {**status(),"broker":"other"}, {**status(),"symbol":"fx.EURUSD"},
                      {**status(),"sandbox":True}, {**status(),"status":"CLOSED"}]:
            with self.subTest(value), self.assertRaises(market.NoData):
                market.verify_status(value, NOW)
        self.assertEqual(market.verify_status(status(), NOW), (NOW-1)*1000)

    def test_stream_rejects_wrong_pair_and_sandbox(self):
        row = {**price()["candles"][0], "at": NOW-.3}
        self.assertEqual(market.stream_sample(row, NOW).price, 1100020)
        for patch_row in [{"time":SLOT}, {"sandbox":True}, {"symbol":"EURUSD_otc"},
                          {"at":NOW-3}, {"at":NOW+1}, {"broker":"other"}, {"locked":True}]:
            with self.subTest(patch_row), self.assertRaises(market.NoData):
                market.stream_sample({**row, **patch_row}, NOW)

    def test_both_directions_exact_five_seconds_and_no_overlap(self):
        for side in (1,-1):
            w = market.Window()
            end = NOW * 1000
            call = move(w, side, end)["call"]
            self.assertEqual(call["side"], side)
            self.assertEqual(call["expires_ms"] - call["issued_ms"], 5000)
            for i in range(1,5):
                w.accept(point(end + i*1000, side * (5-i)))
                self.assertEqual(w.view(end + i*1000)["call"], call)
            self.assertEqual(w.checks, 5)  # still analyzing during the call
            self.assertIsNone(w.view(end+5000)["call"])
            self.assertEqual(w.signals, 1)
            w.accept(point(end+5000,0))
            self.assertEqual(w.view(end+5000)["call"]["side"], -side)
            self.assertEqual(w.signals, 2)

    def test_no_countdown_or_fake_signals_on_gaps_or_mixed_moves(self):
        w = market.Window()
        for values in ([0,0,0,0,0,0], [0,1,-1,2,1,0], [0,0,0,0,90,91], [2,3,4,5,6,6]):
            w.clear("warming","")
            for i, val in enumerate(values):
                w.accept(point(10000 + i*1000, val))
            self.assertIsNone(w.view(15000)["call"])
        w.clear("warming","")
        move(w)
        t = NOW * 1000
        self.assertIsNone(w.view(t+market.FRESH_MS)["call"])
        self.assertIsNone(w.view(t-500)["call"])
        w.accept(point(t+3000,8))
        self.assertIsNone(w.active)
        self.assertEqual(w.phase, "warming")
        self.assertEqual(len(w.history), 1)

    def test_invalid_order_or_stale_flat_feed_clears_old_signal(self):
        w = market.Window()
        end = NOW * 1000
        move(w)
        w.accept(point(end,20))
        self.assertIsNone(w.active)
        self.assertFalse(w.points)
        move(w)
        w.accept(point(end+1500,5,end))
        w.accept(point(end+3000,5,end))
        self.assertIsNone(w.active)
        self.assertEqual(w.phase,"delayed")
        move(w)
        w.accept(point(end+600,7,end-10))
        self.assertFalse(w.points)

    def test_sampled_cadence_and_warmup(self):
        w = market.Window()
        for i, t in enumerate([0,1450,2900,4350,5800]):
            w.accept(point(t+10000,i))
            v = w.view(t+10000)
            if t < 5000:
                self.assertIsNone(v["call"])
                self.assertEqual(v["phase"],"warming")
        self.assertEqual(w.checks,1)
        self.assertEqual(v["call"]["side"],1)
        self.assertEqual(v["moves"],[1,1,1,1])

    def test_history_bounded_no_raw_prices_or_legacy_candles(self):
        w = market.Window()
        for i in range(500):
            w.accept(point(NOW*1000+i*1000,i))
        self.assertEqual(len(w.history),48)
        self.assertGreater(w.history[0]["issued_ms"],w.history[-1]["issued_ms"])
        self.assertNotIn('"price"',json.dumps(list(w.history)))
        self.assertNotIn('"close"',json.dumps(w.view(NOW*1000+499000)))

    def test_movement_trace_is_coarse_bounded_and_never_crosses_a_gap(self):
        self.assertEqual([market.movement_band(d) for d in (0, 1, 14, 15, 34, 35, 74, 75, -300)],
                         [0, 1, 1, 2, 2, 3, 3, 4, -4])
        w = market.Window()
        now = NOW * 1000
        for i in range(50):
            now += 1600
            w.accept(point(now, i * 2))
        v = w.view(now)
        self.assertEqual(v["trace"], [(now - i * 1600, 2) for i in reversed(range(40))])
        self.assertEqual(v["call"]["side"], 1)
        self.assertEqual(w.view(now + market.FRESH_MS)["trace"], [])
        w.accept(point(now + 3000, -10))
        self.assertEqual(w.view(now + 3000)["trace"], [(now + 3000, 0)])
        self.assertEqual(w.view(now + 3000)["moves"], [])
        w.clear("idle", "no viewers")
        self.assertEqual(w.view(now + 3000)["trace"], [])
        self.assertTrue(w.history)

    def test_chart_has_no_invented_steps_and_does_not_change_scoring(self):
        w = market.Window()
        end = NOW * 1000
        result = move(w, -1, end)
        self.assertEqual(result["trace"], [(end - 5000, 0)] +
                         [(end - 1000 * i, -1) for i in reversed(range(5))])
        self.assertEqual(result["moves"], [-1] * 5)
        self.assertEqual(result["call"]["side"], -1)
        self.assertEqual(result["call"]["expires_ms"], end + 5000)
        self.assertEqual(w.checks, 1)
        self.assertEqual(w.signals, 1)
        w.accept(point(end + 1000, -5))
        self.assertEqual(w.view(end + 1000)["trace"][-1], (end + 1000, 0))
        w.accept(point(end + 900, 5))
        self.assertEqual(w.view(end + 1000)["trace"], [])

    def test_miniapp_authentication(self):
        self.assertEqual(validate_init_data(auth(), TOKEN, NOW)["id"], int(CHAT))
        for raw in [auth(NOW - 3601), auth(NOW + 31), auth() + "&auth_date=42", auth() + "0", "x", ""]:
            self.assertIsNone(validate_init_data(raw, TOKEN, NOW))


class BotTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.net = Services()
        self.bot = self.net.bot()

    async def asyncTearDown(self):
        await self.bot.live.close()
        await self.net.client.aclose()

    def finish_call(self, live, direction=1, result=1):
        end = self.net.now * 1000
        move(live.window,direction,end)
        # Only change the last quote; no fresh direction on this same tick.
        for dt in (1600,3200,4800,6400):
            live.window.accept(point(end+dt,direction * (5 + (result if dt>=4800 else 0))))
        # Leave space for the next fixture's five-second warmup.
        self.net.now += 15
        self.assertIsNone(live.window.active)
        self.assertEqual(live.window.history[0]["offset_ms"],-200)
        return end

    async def test_shared_score_private_history_and_newest_only_result(self):
        live = self.bot.live
        before = live.snapshot(CHAT)
        self.assertIn("Estimated win rate: —",score_text(before))
        end = self.finish_call(live)
        full = live.snapshot(CHAT)
        self.assertEqual(full["history"][0]["result"],"win")
        self.assertEqual(full["score"]["wins"],1)
        self.assertEqual(full["score"]["since_ms"],end)
        for _ in range(4):
            small = live.snapshot("other",history=False)
            self.assertNotIn("history",small)
            self.assertEqual(small["last_result"],full["history"][0])
            self.assertEqual(small["score"],full["score"])
        self.assertIn("Past · Win",history_text(full))
        self.assertNotIn("price",json.dumps(full["score"]))
        self.assertNotIn("runs",json.dumps(full))
        self.assertFalse(self.net.posted)

    async def test_score_survives_cold_boot_and_does_not_create_a_subscriber(self):
        await self.bot.vault.read()
        live = self.bot.live
        self.finish_call(live)
        self.finish_call(live,-1,-1)
        self.finish_call(live,1,0)
        move(live.window,end=self.net.now*1000)
        # Closing before the result must persist a skip as well.
        await live.close()
        self.assertNotIn("wins",self.net.doc["ciphertext"])
        cold = self.net.bot()
        await cold.vault.read()
        self.assertEqual(cold.vault.state["users"],{})
        self.assertFalse(cold.live.window.history)
        s = cold.live.score.view()
        self.assertEqual([s[k] for k in ("wins","losses","ties","skipped")],[1,1,1,1])
        self.assertEqual(s["scope"],"total")
        self.assertFalse(s["pending"])
        self.assertNotIn("side",json.dumps(cold.vault.state[cold.live.score.key]))
        self.assertNotIn("price",json.dumps(cold.vault.state[cold.live.score.key]))
        await cold.receive(message("/signalscore"))
        body = self.net.posted[-1][1]["text"]
        self.assertIn("50.0% (2 decided)",body)
        self.assertIn("Ties: 1 · Skipped: 1",body)
        self.assertIn("Not broker results",body)
        self.assertFalse(cold.live.active())
        self.assertEqual(self.net.candle_requests,0)
        other = Bot(TOKEN,self.net.client,api_key="fixture",clock=lambda: self.net.now, stream=True)
        await other.vault.read()
        self.assertEqual(other.live.score.view()["wins"],0)
        await other.live.close()
        await cold.live.close()

    async def test_async_score_save_can_retry_an_unknown_commit_without_counting_twice(self):
        live = self.bot.live
        self.finish_call(live)
        original = self.bot.vault.change
        async def unconfirmed(apply):
            await original(apply)
            self.bot.vault.ready = False
            raise StorageError("reply lost")
        with patch.object(self.bot.vault,"change",unconfirmed):
            live.publish()
            await live.score.writer
        self.assertEqual(live.score.view()["scope"],"cached")
        self.assertEqual(live.score.view()["wins"],1)
        self.finish_call(live)
        await live.score.close()
        cold = self.net.bot()
        await cold.vault.read()
        self.assertEqual(cold.live.score.view()["wins"],2)
        await cold.live.close()

    async def test_score_writes_merge_with_other_worker_and_settings_on_conflict(self):
        other = self.net.bot()
        await self.bot.vault.read()
        await other.vault.read()
        self.finish_call(self.bot.live,1,1)
        self.finish_call(other.live,-1,-1)
        await self.bot.receive(message("/start"))
        await asyncio.gather(self.bot.live.score.close(),other.live.score.close())
        self.finish_call(self.bot.live,1,1)
        await self.bot.live.score.close()
        await other.vault.read(force=True)
        s = other.live.score.view()
        self.assertEqual((s["wins"],s["losses"]),(2,1))
        self.assertTrue(other.vault.state["users"][CHAT]["enabled"])
        await other.live.close()

    async def test_score_is_still_available_during_a_store_outage_and_resyncs(self):
        live = self.bot.live
        self.net.store_down = True
        self.finish_call(live)
        live.publish()
        await live.score.writer
        self.assertEqual(live.score.view()["scope"],"session")
        self.assertEqual(live.score.view()["wins"],1)
        await self.bot.receive(message("/signalscore"))
        self.assertIn("This Render session only",self.net.posted[-1][1]["text"])
        self.net.store_down = False
        self.finish_call(live,1,-1)
        await live.score.close()
        self.assertEqual(live.score.view()["scope"],"total")
        self.assertEqual(live.score.view()["losses"],1)
        self.assertEqual(live.score.view()["wins"],1)

    async def test_feed_stall_skips_once_without_waiting_for_next_quote(self):
        async def quotes():
            for i in range(6):
                yield point(NOW*1000-5000+i*1000,i)
            await asyncio.Event().wait()
        self.bot.feed.quotes = quotes
        live = self.bot.live
        live.touch(CHAT,"a")
        await asyncio.sleep(.04)
        self.assertTrue(live.score.view()["pending"])
        self.net.now += 3
        live.publish()
        await asyncio.sleep(.04)
        self.assertFalse(live.score.view()["pending"])
        self.assertEqual(live.score.view()["skipped"],1)
        self.assertEqual(live.window.history[0]["result"],"skipped")
        live.leave(CHAT,"a")
        await asyncio.sleep(.04)
        self.assertEqual(live.score.view()["skipped"],1)

    async def test_storage_retry_after_last_viewer_leaves_never_starts_prices(self):
        live = self.bot.live
        self.net.store_down = True
        move(live.window)
        live.window.clear("idle", "Finished viewing")
        live.score.backoff = .03
        live.publish()
        await live.score.writer
        self.assertIsNotNone(live.score.retry)
        self.net.store_down = False
        for _ in range(100):
            if self.net.doc["revision"]:
                break
            await asyncio.sleep(.01)
        self.assertEqual(self.net.doc["revision"], 1)
        self.assertIsNone(live.score.retry)
        self.assertFalse(live.active())
        self.assertIsNone(live._pump)
        self.assertEqual(self.net.candle_requests, 0)
        self.assertEqual(self.net.posted, [])
        cold = self.net.bot()
        await cold.vault.read()
        self.assertEqual(cold.live.score.view()["skipped"], 1)
        await cold.live.close()

    async def test_idempotent_private_start_no_automatic_spam(self):
        await self.bot.receive(message())
        await self.bot.receive(message())
        self.assertEqual(len(self.net.posted),1)
        self.assertIn("5s",self.net.posted[0][1]["text"])
        self.assertNotIn(CHAT,self.net.doc["ciphertext"])
        self.assertNotIn("enabled",self.net.doc["ciphertext"])
        cold = self.net.bot()
        await cold.vault.read()
        self.assertTrue(cold.vault.state["users"][CHAT]["enabled"])
        self.assertFalse(cold.live.active())
        move(cold.live.window)
        await cold.dispatch({CHAT},set())
        self.assertEqual(len(self.net.posted),1)

    async def test_no_feed_on_bootstrap_profile_or_heartbeat(self):
        await self.bot.bootstrap()
        await self.bot.receive(message("/history"))
        await self.bot.receive(message("/signals",2))
        self.assertEqual(self.net.candle_requests,0)
        self.assertFalse(self.bot.live.active())
        self.assertEqual(self.bot.live.window.phase,"idle")

    async def test_user_presence_shared_and_expiring(self):
        count = 0

        async def quotes():
            nonlocal count
            count += 1
            yield point(NOW*1000)
            await asyncio.Event().wait()

        self.bot.feed.quotes = quotes
        live = self.bot.live
        live.touch(CHAT,"1")
        live.touch(CHAT,"2")
        live.touch("viewer","3")
        await asyncio.sleep(.03)
        self.assertEqual(count,1)
        self.assertEqual(live.window.samples,1)
        live.leave(CHAT,"1")
        self.assertEqual(live.active(),{CHAT,"viewer"})
        live.leave(CHAT,"2")
        self.assertEqual(live.active(),{"viewer"})
        self.net.now += PRESENCE_SECONDS+1
        self.assertFalse(live.active())
        await asyncio.sleep(.32)
        self.assertEqual(live.window.phase,"idle")
        self.assertIsNone(live._pump)
        self.assertFalse(live.window.points)

    async def test_public_preview_is_limited_and_does_not_use_other_brokers(self):
        sample = await self.bot.feed.sample()
        self.assertEqual(sample.price,1100020)
        self.assertEqual(self.net.candle_requests,1)
        self.assertEqual(self.bot.feed.kind,"preview")
        self.assertFalse(self.net.posted)
        for i in range(market.REQUEST_LIMIT - 2):
            self.bot.feed.gate()
        with self.assertRaises(market.NoData):
            self.bot.feed.gate()
        self.net.now += 61
        self.bot.feed.gate()

    async def test_limits_honored_and_restored(self):
        for value, wait in ((429,70),(503,55)):
            f = market.Feed(self.net.client, clock=lambda:self.net.now)
            with self.assertRaises(market.NoData):
                f.check(httpx.Response(value,headers={"Retry-After":str(wait)}))
            self.assertGreaterEqual(f.retry_at,self.net.now+wait)
            with self.assertRaises(market.NoData):
                f.gate()
        self.net.quota = True
        with self.assertRaises(market.NoData):
            await self.bot.feed.sample()
        await self.bot.save_limit()
        fresh = self.net.bot()
        await fresh.bootstrap()
        with self.assertRaises(market.NoData):
            fresh.feed.gate()
        self.assertEqual(self.net.candle_requests,1)

    async def test_authorization_denial_blocked_on_restart(self):
        self.net.auth_error = True
        with self.assertRaises(market.NoData):
            await self.bot.feed.sample()
        self.assertTrue(self.bot.feed.blocked)
        await self.bot.save_limit()
        fresh = self.net.bot()
        await fresh.bootstrap()
        with self.assertRaises(market.NoData):
            fresh.feed.gate()
        self.assertEqual(self.net.candle_requests,1)
        other = Bot(TOKEN,self.net.client,api_key="new-test-key",clock=lambda:self.net.now)
        await other.bootstrap()
        self.assertFalse(other.feed.blocked)

    async def test_reject_old_response_date_and_honor_daily_limit(self):
        f = self.bot.feed
        with self.assertRaises(market.NoData):
            f.check(httpx.Response(200,headers={"Date":"Fri, 25 Dec 2026 10:30:00 GMT"}))
        f.check(httpx.Response(200,headers={"X-RateLimit-Remaining-Day":"0",
                                           "X-RateLimit-Reset-Day":str(NOW+90)}))
        with self.assertRaises(market.NoData):
            f.gate()
        self.net.now += 92
        f.gate()

    async def test_authorized_stream_no_fallback_to_public_after_denial(self):
        async def serve(req):
            self.assertEqual(req.url.path,"/v1/stream")
            self.assertEqual(req.url.params["symbol"],market.INSTRUMENT)
            self.assertEqual(req.headers.get("Authorization"),"Bearer test-only")
            row = {**price()["candles"][0],"at":NOW-.2}
            event = "data: " + json.dumps(row) + "\n\n"
            return httpx.Response(200,headers={"Content-Type":"text/event-stream"},text=event*2)

        async with httpx.AsyncClient(transport=httpx.MockTransport(serve)) as client:
            f = market.Feed(client,TOKEN,True,clock=lambda:self.net.now)
            rows = [r async for r in f.quotes()]
            self.assertEqual(len(rows),1)
            self.assertEqual(rows[0].price,1100020)
            without = market.Feed(client,"",True,clock=lambda:self.net.now)
            with self.assertRaises(market.NoData):
                await anext(without.quotes())

    async def test_store_outage_does_not_block_live_view(self):
        self.net.store_down = True
        with self.assertRaises(StorageError):
            await self.bot.vault.read()
        self.bot.live.touch(CHAT,"a")
        await asyncio.sleep(.04)
        self.assertEqual(self.net.candle_requests,1)
        self.assertEqual(self.bot.live.window.samples,1)
        self.assertFalse(self.net.posted)

    async def test_pin_only_updates_for_own_session_and_stops(self):
        await self.bot.receive(message("/pin"))
        await self.bot.receive(message("/pin",2))
        pins = [b for action,b in self.net.posted if action == "pinChatMessage"]
        self.assertEqual(pins,[{"chat_id":CHAT,"message_id":11,"disable_notification":True}])
        self.net.posted.clear()
        await self.bot.dispatch({"other"},set())
        self.assertFalse(self.net.posted)
        self.bot.live.viewers[CHAT,"test"] = self.net.now+8
        move(self.bot.live.window,-1)
        await self.bot.dispatch({CHAT},set())
        self.assertEqual(self.net.posted[-1][0],"editMessageText")
        self.assertIn("LOWER",self.net.posted[-1][1]["text"])
        self.assertEqual(self.net.posted[-1][1]["message_id"],11)
        self.net.now += 9
        await self.bot.dispatch(set(),{CHAT})
        self.assertIn("idle",self.net.posted[-1][1]["text"])
        self.assertIn("Previous call",self.net.posted[-1][1]["text"])
        self.assertEqual(len(self.net.posted),2)
        await self.bot.receive(message("/unpin",3))
        self.assertEqual(self.net.posted[-2],("unpinChatMessage",{"chat_id":CHAT,"message_id":11}))

    async def test_only_explicit_banner_session_can_send_fresh_calls(self):
        await self.bot.receive(message("/start"))
        w = self.bot.live.window
        move(w)
        self.assertFalse(await self.bot._banner(CHAT))
        self.bot.live.watches[CHAT] = self.net.now + WATCH_SECONDS
        self.assertTrue(await self.bot._banner(CHAT))
        self.assertFalse(await self.bot._banner(CHAT))
        self.assertFalse(await self.bot._banner("someone"))
        self.assertEqual(self.net.posted[-1][1]["chat_id"],CHAT)
        self.assertIn("HIGHER",self.net.posted[-1][1]["text"])
        self.assertEqual(self.net.posted[-1][1]["reply_markup"]["inline_keyboard"][1][0]["callback_data"],"menu:quiet")
        self.net.now += BANNER_GAP + 1
        self.assertFalse(await self.bot._banner(CHAT))
        move(w,-1,end=self.net.now*1000)
        self.assertTrue(await self.bot._banner(CHAT))
        self.assertEqual(self.bot.vault.state["users"][CHAT]["received"],2)
        self.net.now += WATCH_SECONDS
        move(w,1,end=self.net.now*1000)
        self.assertFalse(await self.bot._banner(CHAT))
        self.assertFalse(self.bot.live.active())

    async def test_watch_and_quiet_are_independent_of_open_viewers(self):
        await self.bot.receive(message("/watch"))
        self.assertTrue(self.bot.live.watch_until(CHAT))
        await self.bot.receive(message("/quiet",2))
        self.assertFalse(self.bot.live.watch_until(CHAT))
        await self.bot.receive(message("/watch",3))
        await self.bot.receive(message("/stop",4))
        self.assertFalse(self.bot.live.active())

    async def test_telegram_throttle_or_block_never_retries_old_signal(self):
        await self.bot.receive(message("/start"))
        self.bot.live.watches[CHAT] = NOW+100
        self.net.limited = True
        move(self.bot.live.window)
        self.assertTrue(await self.bot._banner(CHAT))
        self.assertEqual(self.bot.vault.state["failed"],1)
        self.assertFalse(await self.bot._banner(CHAT))
        self.net.now += 30
        self.net.reject = True
        move(self.bot.live.window,-1,self.net.now*1000)
        await self.bot._banner(CHAT)
        self.assertFalse(self.bot.live.watch_until(CHAT))
        self.assertFalse(self.bot.vault.state["users"][CHAT]["enabled"])

    async def test_previous_session_history_is_not_a_live_signal(self):
        move(self.bot.live.window)
        self.bot.live.window.clear("idle","idle")
        await self.bot.receive(message("/history"))
        text = self.net.posted[-1][1]["text"]
        self.assertIn("Past",text)
        self.assertIn("HIGHER",text)
        self.assertNotIn("Active",text)
        self.assertNotIn("close:",text)
        self.assertNotIn("30-minute",text)
        await self.bot.receive(message("/signals",2))
        self.assertIn("Not a new signal",self.net.posted[-1][1]["text"])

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

    async def test_corrupt_state_does_not_get_reset(self):
        await self.bot.receive(message())
        self.net.doc["ciphertext"] += "x"
        self.net.doc["ciphertext"] = "xxxx" + self.net.doc["ciphertext"][4:]
        before = copy.deepcopy(self.net.doc)
        with self.assertRaises(StorageError):
            await self.net.bot().vault.read()
        self.assertEqual(before, self.net.doc)
        self.assertEqual(self.net.candle_requests, 0)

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
            await self.bot.refresh_pins(only=CHAT)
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


class JournalTests(unittest.TestCase):
    def setUp(self):
        self.net = Services()
        self.bot = self.net.bot()
        app.app.state.bot = self.bot
        self.client = TestClient(app.app)
        self.nonce = 0

    def tearDown(self):
        self.client.close()
        asyncio.run(self.net.client.aclose())

    def book(self, mode="demo", who=CHAT):
        return self.client.post("/api/me", json={"initData": auth(self.net.now, who)}).json()["journals"][mode]

    def command(self, kind, mode="demo", who=CHAT, **fields):
        self.nonce += 1
        args = {"kind": kind, "version": self.book(mode, who)["version"]}
        if kind != "page":
            args["request_id"] = f"{self.nonce:024x}"
        return {"initData": auth(self.net.now, who), "mode": mode, "action": {**args, **fields}}

    def request(self, data, status=200):
        res = self.client.post("/api/trades", json=data)
        self.assertEqual(res.status_code, status, res.text[:300])
        return res.json().get("book")

    def start(self, mode="demo", who=CHAT, cents=1000, bps=9000, side="up"):
        return self.request(self.command("start", mode, who, side=side, cents=cents, bps=bps))["pending"]["id"]

    def confirm(self, result, mode="demo", who=CHAT, **fields):
        i = self.start(mode, who, **fields)
        self.net.now += 5
        return self.request(self.command("confirm", mode, who, id=i, result=result))

    def test_idle_taps_and_unrelated_signals_never_book_results(self):
        fresh = self.book()
        self.assertFalse(self.bot.vault.state["users"])
        w = self.bot.live.window
        move(w)
        for i in range(1,6):
            w.accept(point((NOW+i)*1000, -i))
        self.assertEqual(w.counts["losses"], 1)
        self.assertEqual(self.book(), fresh)
        trade = self.start()
        self.request(self.command("confirm", id=trade, result="loss"),409)
        self.request(self.command("edit", id=trade, result="loss"),409)
        self.request(self.command("start", side="down", cents=200, bps=9200),409)
        self.net.now += 300
        w.clear("idle","")
        app.app.state.bot = self.net.bot()
        after = self.book()
        self.assertEqual(after["pending"]["id"], trade)
        self.assertEqual((after["win"], after["loss"], after["net_cents"], after["entries"]),(0,0,0,[]))
        self.request(self.command("cancel", id=trade))
        self.assertIsNone(self.book()["pending"])
        self.assertEqual(self.net.candle_requests, 0)
        self.assertFalse(self.net.posted)

    def test_actual_confirmations_result_corrections_and_individual_delete(self):
        a = self.confirm("win", cents=45100)
        self.assertEqual(a["net_cents"],40590)
        b = self.confirm("loss", side="down", cents=250)
        c = self.confirm("tie", cents=983)
        self.assertEqual((c["win"],c["loss"],c["tie"],c["net_cents"]),(1,1,1,40340))
        self.assertIsNone(c["pending"])
        self.assertEqual([x["result"] for x in c["entries"]],["tie","loss","win"])
        middle = b["entries"][0]["id"]
        fixed = self.request(self.command("edit", id=middle, result="win"))
        self.assertEqual((fixed["win"],fixed["loss"],fixed["tie"],fixed["net_cents"]),(2,0,1,40815))
        self.assertEqual(len(fixed["entries"]), 3)
        latest = self.request(self.command("delete", id=middle))
        self.assertEqual(latest["entries"],[c["entries"][0],a["entries"][0]])
        self.assertEqual(latest["net_cents"],40590)
        self.request(self.command("delete", id=middle),409)
        self.request(self.command("confirm",id=middle,result="loss"),409)
        self.assertEqual(self.book(),latest)

    def test_two_accounts_and_both_modes_never_share_history_or_pending(self):
        other = "8598271"
        demo = self.confirm("loss")
        real = self.confirm("win","real",cents=10000)
        foreign = self.confirm("win",who=other,cents=900)
        later = self.start("demo")
        self.request(self.command("delete",id=foreign["entries"][0]["id"]),409)
        self.request(self.command("clear",count=2),409)
        clear = self.request(self.command("clear",count=1))
        self.assertEqual(clear["pending"]["id"],later)
        self.assertEqual([clear[k] for k in ("win","loss","tie","net_cents")],[0,0,0,0])
        self.assertFalse(clear["entries"])
        self.assertNotEqual(clear["version"],demo["version"])
        self.assertEqual(self.book("real"),real)
        self.assertEqual(self.book(who=other),foreign)
        self.request(self.command("cancel",id=later))
        self.assertIsNone(self.book()["pending"])
        self.assertEqual(len(self.bot.vault.state["users"]),2)
        self.assertFalse(self.bot.live.active())

    def test_retries_after_lost_reply_and_stale_dialog_cannot_write_again(self):
        begin = self.command("start",side="down",cents=799,bps=8075)
        first = self.request(begin)
        self.assertEqual(self.request(begin),first)
        i = first["pending"]["id"]
        self.net.now += 5
        finish = self.command("confirm",id=i,result="win")
        stale = self.command("confirm",id=i,result="loss")
        a = self.request(finish)
        self.assertEqual(self.request(finish),a)
        self.assertEqual(self.request(stale,409),a)
        self.assertEqual((a["win"],a["loss"],len(a["entries"])),(1,0,1))
        clear = self.command("clear",count=1)
        self.confirm("loss")
        self.request(clear,409)
        zero = self.request(self.command("clear",count=2))
        self.assertEqual(self.request(finish,409),zero)
        self.assertEqual(self.request(begin,409),zero)
        self.assertEqual(self.book(),zero)

    def test_journal_actions_strictly_validate_scope_and_amounts(self):
        ok = self.command("start",side="up",cents=1000,bps=9000)
        for key,value in (("chat",CHAT),("mode","both"),("owner","1"),("version","0")):
            self.request({**ok,key:value},422)
        for key,val in (("cents",0),("cents",True),("cents",5.5),("cents","12"),("cents",10_000_001),
                        ("bps",-1),("bps",10_001),("bps",True),("side","HIGHER"),("result","loss"),
                        ("id",NOW*1000),("version","bad"),("request_id","1"),("profit",1),("kind","order")):
            self.request({**ok,"action":{**ok["action"],key:val}},422)
        for kind in ("confirm","edit"):
            self.request(self.command(kind,id=NOW*1000,result="auto"),422)
        self.request(self.command("clear"),422)
        self.request(self.command("clear", count=0),422)
        for bad in ("",auth(NOW-3601),"not-signed"):
            self.request({**ok,"initData":bad},401)
        self.bot.allowed = {"1"}
        self.request(ok,403)
        self.assertFalse(self.bot.vault.state["users"])

    def test_private_history_is_not_in_live_data_guest_endpoints_or_banners(self):
        own = self.confirm("win", cents=87401)
        self.assertNotIn("87401", self.net.doc["ciphertext"])
        self.assertNotIn("journals_v1", self.net.doc["ciphertext"])
        me = self.client.post("/api/me", json={"initData":auth()}).json()
        self.assertNotIn("last_request",json.dumps(me))
        self.assertNotIn("journals_v1",json.dumps(me))
        for public in (self.client.get("/health").json(),
                       self.client.post("/api/me",json={}).json(),
                       self.bot.live.snapshot(CHAT),me["user"]):
            self.assertNotIn("journals",public)
            self.assertNotIn(own["version"],json.dumps(public))
            self.assertNotIn("87401",json.dumps(public))
        self.assertFalse(self.net.posted)
        self.assertFalse(self.bot.live.active())

    def test_my_stats_is_not_the_shared_score_and_delete_needs_confirmation(self):
        self.confirm("win",cents=58600)
        self.confirm("loss")
        self.confirm("tie")
        self.confirm("loss","real")
        asyncio.run(self.bot.receive(message("/stats",71)))
        body = self.net.posted[-1][1]["text"]
        self.assertIn("Demo · Win rate: 50.0%",body)
        self.assertIn("Real · Win rate: 0.0%",body)
        self.assertNotIn("586",body)
        self.assertIn("Demo 50.0% · Real 0.0%",self.bot.card(CHAT))
        self.assertNotIn("My win rate",self.bot.card("123"))
        asyncio.run(self.bot.receive(message("/delete",72)))
        self.assertIn("/delete all",self.net.posted[-1][1]["text"])
        self.assertEqual(self.book()["loss"],1)
        asyncio.run(self.bot.receive(message("/delete all",73)))
        self.assertNotIn(CHAT,self.bot.vault.state["users"])
        self.assertFalse(self.book()["entries"] or self.book("real")["entries"])

    def test_journal_no_silent_overflow_no_mutation_when_storage_is_down(self):
        self.confirm("win")
        with patch.object(journal,"START_BUDGET",0):
            self.request(self.command("start", side="down", cents=200, bps=9200),409)
        begin = self.command("start", side="down", cents=100, bps=8700)
        self.net.store_down = True
        self.request(begin,503)
        self.assertIsNone(self.client.post("/api/me",json={"initData":auth()}).json()["journals"])
        self.assertNotIn("100.0%",self.net.doc["ciphertext"])
        self.net.store_down = False
        self.assertIsNone(self.book()["pending"])
        self.assertEqual(self.book()["win"],1)
        self.request(self.command("clear",count=1))
        self.assertFalse(self.book()["entries"])

    def test_paged_history_can_delete_an_old_trade_not_just_the_most_recent(self):
        first = self.confirm("loss")["entries"][0]
        for _ in range(journal.PAGE_SIZE):
            self.confirm("win",cents=1,bps=5000)
        self.assertEqual(self.book()["net_cents"],journal.PAGE_SIZE - 1000)
        self.assertTrue(self.book()["more"])
        page = self.command("page",offset=journal.PAGE_SIZE)
        result = self.request(page)
        self.assertEqual(result["entries"],[first])
        self.assertFalse(result["more"])
        new = self.request(self.command("delete",id=first["id"]))
        self.assertEqual((new["loss"],new["net_cents"],new["more"]),(0,journal.PAGE_SIZE,False))
        self.request(page,409)
        app.app.state.bot = self.net.bot()
        self.assertEqual(self.book(),new)

    def test_only_the_owners_requested_pin_refreshes_on_win_rate_changes(self):
        with patch.object(self.bot.live, "refresh_card") as refresh:
            self.confirm("loss")
            refresh.assert_not_called()
            asyncio.run(self.bot.set_pin(CHAT, True))
            self.net.posted.clear()
            self.confirm("win")
            refresh.assert_called_once_with(CHAT)
            self.confirm("tie")
            refresh.assert_called_once_with(CHAT)
            self.assertIn("Demo 50.0%",self.bot.card(CHAT))
            self.request(self.command("clear",count=3))
            self.assertEqual(refresh.call_count,2)
            self.assertNotIn("50.0%",self.bot.card(CHAT))
            self.assertFalse(self.bot.live.active())
        async def edit_existing():
            self.bot.live.refresh_card(CHAT)
            await asyncio.gather(*self.bot.live._listeners)
        asyncio.run(edit_existing())
        self.assertEqual([name for name,_ in self.net.posted],["editMessageText"])
        self.assertEqual(self.net.posted[0][1]["chat_id"],CHAT)
        self.assertNotIn("My win rate",self.net.posted[0][1]["text"])
        self.assertEqual(self.net.candle_requests,0)

    def test_simultaneous_workers_compare_per_user_versions(self):
        # Both server instances load the same old ledger; only one result wins.
        row = self.start()
        self.net.now += 5
        good = self.command("confirm", id=row, result="win")
        late = self.command("confirm", id=row, result="loss")
        other = self.net.bot()
        asyncio.run(other.vault.read())
        good_book = self.request(good)
        app.app.state.bot = other
        self.assertEqual(self.request(late,409),good_book)
        self.assertEqual(self.book(),good_book)
        self.assertEqual(self.book()["loss"],0)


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
            self.assertEqual(self.client.post("/internal/scan", headers=headers).json()["result"], "paused")
        s = self.client.get("/health").json()
        self.assertEqual(s["symbol"], "EUR/USD OTC")
        self.assertFalse(s["scanning"])
        self.assertEqual(s["period_seconds"], 5)
        self.assertTrue(s["score_tracking"])
        self.assertEqual([s[k] for k in ("decided", "ties", "skipped")], [0, 0, 0])
        self.assertNotIn("score",s)
        self.assertNotIn("wins",s)
        self.assertEqual(self.net.candle_requests, 0)
        self.assertNotIn("evaluation", s)
        self.assertNotIn(CHAT, json.dumps(s))
        body = {"initData": auth(), "enabled": False}
        self.assertEqual(self.client.post("/api/settings", json={**body, "symbols": []}).status_code, 422)
        self.assertFalse(self.client.post("/api/settings", json=body).json()["user"]["enabled"])
        self.assertFalse(self.client.post("/api/me", json={"initData": auth()}).json()["user"]["enabled"])

    def test_private_controls_never_accept_guest_expired_or_foreign_chat(self):
        for path, params in (("/api/test", {}), ("/api/pin", {"enabled": True}),
                             ("/api/watch", {"enabled": True}), ("/api/live", {"session": "a"*24})):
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
        move(self.bot.live.window)
        own = self.client.post("/api/me", json=body).json()
        self.assertEqual(own["user"]["test"]["status"], "accepted")
        guest = self.client.post("/api/me", json={}).json()
        self.assertNotIn("last_signal", guest)
        self.assertNotIn("history", guest)
        self.assertNotIn("score", guest)
        self.assertNotIn("trace", guest)
        self.assertNotIn(CHAT, json.dumps(guest))
        self.assertNotIn("pin_id", json.dumps(guest))
        self.assertNotIn("user", guest)
        self.assertNotIn("history", self.client.get("/health").json())
        self.assertNotIn("trace", self.client.get("/health").json())
        user = self.client.post("/api/settings", json=dict(body, enabled=False)).json()["user"]
        self.assertFalse(user["pinned"])
        self.assertEqual(self.net.posted[-1][0], "unpinChatMessage")

    def test_signed_websocket_snapshot_has_no_raw_quote_or_private_data(self):
        with self.client.websocket_connect("/api/live", headers={"Origin": PUBLIC_URL}) as ws:
            ws.send_json({"initData":auth(),"session":"1"*24})
            data = ws.receive_json()
            self.assertEqual(data["period_seconds"],5)
            self.assertEqual(data["instrument"],"po.EURUSD_otc")
            self.assertNotIn(CHAT,json.dumps(data))
            self.assertNotIn(TOKEN,json.dumps(data))
            self.assertNotIn('"price"',json.dumps(data))
            self.assertNotIn('"user"',json.dumps(data))
            self.assertEqual(data["score"]["wins"],0)
            self.assertNotIn("runs",data["score"])
            ws.send_json({"session":"1"*24,"after":data["revision"]})
            self.assertIn(ws.receive_json()["phase"],("connecting","warming"))
            ws.send_json({"session":"1"*24,"leave":True})

    def test_signed_socket_issues_resolves_and_delivers_one_incremental_score(self):
        settle = threading.Event()

        async def sample_path():
            for i in range(6):
                yield point(NOW*1000 - 5000 + i*1000, i)
            while not settle.is_set():
                await asyncio.sleep(.005)
            for i in range(1, 6):
                self.net.now = NOW + i
                yield point(self.net.now * 1000, 5 + int(i == 5))
            await asyncio.Event().wait()

        self.bot.feed.quotes = sample_path
        key = {"session": "e"*24}
        with self.client.websocket_connect("/api/live", headers={"Origin": PUBLIC_URL}) as ws:
            ws.send_json(dict(key, initData=auth()))
            data = ws.receive_json()
            for _ in range(4):
                if data["call"]:
                    break
                ws.send_json(dict(key, after=data["revision"]))
                data = ws.receive_json()
            self.assertEqual(data["call"]["side"], 1)
            self.assertEqual(data["history"][0]["issued_ms"], NOW*1000)
            self.assertTrue(data["score"]["pending"])
            self.assertEqual(data["score"]["wins"], 0)
            settle.set()
            ws.send_json(dict(key, after=data["revision"], last_ms=NOW*1000))
            settled = ws.receive_json()
            self.assertIsNone(settled["call"])
            self.assertNotIn("history", settled)
            self.assertEqual(settled["last_result"]["result"], "win")
            self.assertEqual(settled["last_result"]["offset_ms"], 0)
            self.assertFalse(settled["score"]["pending"])
            self.assertEqual(settled["score"]["wins"], 1)
            self.assertNotIn('"price"',json.dumps(settled))
            self.assertNotIn(self.bot.live.score.run,json.dumps(settled))
            ws.send_json(dict(key, leave=True))
        self.assertEqual(self.net.posted, [])

    def test_socket_rejects_unsigned_and_other_origin(self):
        for origin, init in [(PUBLIC_URL,""),("https://example.org",auth())]:
            with self.assertRaises(WebSocketDisconnect):
                with self.client.websocket_connect("/api/live",headers={"Origin":origin}) as ws:
                    ws.send_json({"initData":init,"session":"a"*24})
                    ws.receive_json()
        self.assertEqual(self.net.candle_requests,0)

    def test_signed_http_fallback_and_leave(self):
        body = {"initData":auth(),"session":"e"*24}
        for field in ("score", "wins", "last_result", "mode"):
            self.assertEqual(self.client.post("/api/live",json={**body,field:1}).status_code,422)
        data = self.client.post("/api/live",json=body).json()
        self.assertEqual(data["score"]["losses"], 0)
        self.assertNotIn("runs",data["score"])
        self.assertEqual(data["period_seconds"],5)
        self.assertEqual(data["symbol"],market.SYMBOL)
        self.assertIn(CHAT,self.bot.live.active())
        self.assertTrue(self.client.post("/api/live",json={**body,"leave":True}).json()["left"])
        self.assertFalse(self.bot.live.active())

    def test_pages(self):
        for path in ("/", "/app", "/static/app.js", "/static/style.css", "/static/float.js", "/static/live-client.js", "/static/charts.js",
                     "/static/journal.js", "/static/journal.css", "/static/inter-latin.woff2", "/static/inter-OFL.txt", "/terms", "/privacy"):
            self.assertEqual(self.client.get(path).status_code, 200)


if __name__ == "__main__":
    unittest.main()
