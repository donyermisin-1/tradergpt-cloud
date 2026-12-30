"""Render runtime: private Telegram controls for the on-demand 5s scanner."""
from __future__ import annotations

import asyncio
import hmac
import json
import logging
import math
import re
import time
from urllib.parse import parse_qsl

import httpx

from activity import (PENDING_TIMEOUT, PIN_INTERVAL, TEST_INTERVAL, account, card_text,
                      detach_card, history_text, score_text, set_subscription, signal_text)
from live import BANNER_GAP, Live
from deployment import PUBLIC_URL
import market
import journal
from vault import Vault, derive, StorageError

# Never log Telegram HTTP URLs: the token appears in the path.
logging.getLogger("httpx").setLevel(logging.WARNING)
logging.getLogger("httpcore").setLevel(logging.WARNING)

COMMANDS = {
    "start": "Open the EUR/USD OTC 5s scanner",
    "signals": "Current or most recent 5s call",
    "history": "Recent 5s signals with UTC timestamps",
    "watch": "5 min of Telegram alerts while you switch apps",
    "quiet": "Stop signal banners",
    "pin": "Pin one updating card in this chat",
    "unpin": "Remove the pinned card",
    "app": "Open the live scanner",
    "test": "Send one test notification",
    "settings": "Banner and pin settings",
    "stats": "My confirmed trades and win rate · Demo / Real",
    "signalscore": "Bot signal estimates, not your trades",
    "stop": "Stop banners and unpin the chat card",
    "help": "How it works",
    "privacy": "Privacy policy",
    "terms": "Terms of service",
    "delete": "Delete your settings and both trade histories"
}
HELP = ("EUR/USD OTC only · Pocket Option · 5 seconds\n"
        "Open the scanner to start. Render analyzes fresh prices continuously while you’re using it. "
        "Each HIGHER or LOWER call lasts five seconds from its issue time. "
        "Mixed or missing prices give no call. No broker login, extra software or order placement.\n\n"
        "Use My trades to log UP or DOWN. After five seconds, enter Win, Loss or Tie. "
        "Tap a trade to correct or delete it. Clear history resets only the selected mode.\n\n"
        "Always on Top uses picture-in-picture if your Telegram client supports it. "
        "If not, use /watch for temporary Telegram banners when switching apps. "
        "The in-app bar and /pin stay inside Telegram. "
        "Notifications can arrive late; check the end time. Experimental, not a verified prediction.\n\n"
        + "\n".join(f"/{cmd} — {desc}" for cmd, desc in COMMANDS.items()))


def app_button():
    return {"text": "Open 5s scanner", "web_app": {"url": PUBLIC_URL + "/app"}}


def menu(watching=False):
    watch = {"text": "Stop banners" if watching else "Start banners · 5 min",
             "callback_data": "menu:quiet" if watching else "menu:watch"}
    return {"inline_keyboard": [
        [app_button()],
        [{"text": "Latest call", "callback_data": "menu:signals"},
         {"text": "My stats", "callback_data": "menu:stats"},
         {"text": "History", "callback_data": "menu:history"}],
        [watch, {"text": "Help", "callback_data": "menu:help"}]
    ]}


def validate_init_data(raw, token, now):
    if not token or not raw or len(raw) > 8192:
        return None
    try:
        items = parse_qsl(raw, strict_parsing=True, keep_blank_values=True, max_num_fields=32)
        fields = dict(items)
        if len(fields) != len(items):
            return None
        digest = fields.pop("hash")
        check = "\n".join(f"{k}={v}" for k, v in sorted(fields.items()))
        secret = hmac.digest(b"WebAppData", token.encode(), "sha256")
        expected = hmac.digest(secret, check.encode(), "sha256").hex()
        if not hmac.compare_digest(expected, digest) or not -30 <= now - int(fields["auth_date"]) <= 3600:
            return None
        user = json.loads(fields["user"])
        if not isinstance(user, dict) or type(user.get("id")) is not int or user["id"] <= 0 or user.get("is_bot"):
            return None
        return user
    except (KeyError, ValueError, TypeError, OverflowError):
        return None


def message_id(reply):
    result = reply.get("result")
    mid = result.get("message_id") if isinstance(result, dict) else None
    if reply.get("ok") and type(mid) is int and mid > 0:
        return mid
    return None


def outcome(reply):
    if message_id(reply):
        return "accepted"
    return {400: "failed", 403: "blocked", 429: "limited"}.get(reply.get("code"), "unconfirmed")


def app_markup():
    return {"inline_keyboard": [[app_button()]]}


def blocked(user):
    user["enabled"] = False
    detach_card(user)


TEST_TEXT = ("TEST · TraderGPT notifications\n"
             "Telegram received this test for EUR/USD OTC. This is not a trading signal.\n"
             "If notifications are silent, check that this chat and Telegram are not muted.")
TEST_NOTICES = {
    "accepted": "Telegram accepted the test. Check your bot chat.",
    "failed": "Start the bot in a private chat with /start, then try again.",
    "blocked": "Telegram blocked delivery. Unblock the bot and send /start.",
    "limited": "Telegram is rate-limiting messages. Try again later.",
    "unconfirmed": "Test not confirmed. Check your chat before retrying.",
}


class Bot:
    def __init__(self, token, client, allowed=frozenset(), api_key="", clock=time.time, *, stream=False):
        self.client, self.token, self.clock = client, token, clock
        self.api_key, self.allowed = api_key, allowed
        self.vault = Vault(token, client)
        self.webhook_key = derive(token, "telegram-webhook").hex()
        # An explicit credential rejection stays blocked across restarts until
        # an operator changes the credential. Never keep retrying a denied request.
        self.feed_identity = hmac.digest(derive(token, "feed-configuration"),
                                         api_key.encode(), "sha256").hex()
        self.webhook_ok = False
        self.menu_ok = False
        self.username = None
        self.boot = int(clock())
        self.feed = market.Feed(client, api_key, stream, clock)
        self.live = Live(self.feed, clock, self.dispatch, self.save_limit, vault=self.vault)
        self._last_banner = {}
        self._pin_time = {}
        self._pin_text = {}
        self._cooldown = {}
        self._deliver_lock = asyncio.Lock()
        self._setup_lock = asyncio.Lock()

    def permits(self, chat):
        return not self.allowed or chat in self.allowed

    async def telegram(self, method, **params):
        if not self.token:
            return {}
        try:
            r = await self.client.post(f"https://api.telegram.org/bot{self.token}/{method}",
                                       json=params, timeout=8, follow_redirects=False)
            obj = r.json()
            if r.status_code == 200 and isinstance(obj, dict) and obj.get("ok") is True:
                return obj
            if (method == "editMessageText" and r.status_code == 400 and isinstance(obj, dict)
                    and "message is not modified" in str(obj.get("description", "")).lower()):
                return {"ok": False, "code": 400, "unchanged": True}
            if r.status_code == 429 and isinstance(obj, dict):
                delay = (obj.get("parameters") or {}).get("retry_after")
                if type(delay) is int and 0 < delay <= 86400:
                    return {"ok": False, "code": 429, "retry_after": delay}
            return {"ok": False, "code": r.status_code}
        except (httpx.HTTPError, ValueError):
            return {}

    async def setup(self):
        if not self.token:
            return
        async with self._setup_lock:
            if self.webhook_ok and self.menu_ok:
                return
            url = PUBLIC_URL + "/telegram/webhook"
            hook = await self.telegram("setWebhook", url=url, secret_token=self.webhook_key,
                                       allowed_updates=["message", "callback_query"], max_connections=2)
            info = await self.telegram("getWebhookInfo")
            self.webhook_ok = bool(hook.get("ok") and (info.get("result") or {}).get("url") == url)
            identity = await self.telegram("getMe")
            username = (identity.get("result") or {}).get("username") or ""
            if re.fullmatch("[A-Za-z0-9_]{5,32}", username):
                self.username = username
            button = await self.telegram("setChatMenuButton", menu_button={
                "type": "web_app", "text": "Scan 5s", "web_app": {"url": PUBLIC_URL + "/app"}})
            commands = await self.telegram("setMyCommands", commands=[
                {"command": name, "description": desc} for name, desc in COMMANDS.items()])
            self.menu_ok = bool(button.get("ok") and commands.get("ok"))

    async def bootstrap(self):
        async def load():
            try:
                s = await self.vault.read()
                self.feed.blocked |= s["auth_block"] == self.feed_identity
                self.feed.retry_at = max(self.feed.retry_at, s["paused_until"])
            except StorageError:
                pass  # Private settings are optional for the live view.
        await asyncio.gather(load(), self.setup())
        for delay in (12, 40, 90):
            if self.webhook_ok and self.menu_ok and self.vault.ready:
                return
            await asyncio.sleep(delay)
            await asyncio.gather(load(), self.setup())

    async def test_alert(self, chat):
        """Only a signed request or private /test can trigger this. No subscription change."""
        now = int(self.clock())

        def reserve(s):
            user = s["users"].setdefault(chat, account())
            previous = user.get("test")
            if previous and previous["at"] + TEST_INTERVAL > now:
                return False
            user["test"] = {"at": now, "status": "pending"}
            return True

        if not await self.vault.change(reserve):
            return False, "One test per minute. Check your chat or try again shortly."
        reply = await self.telegram("sendMessage", chat_id=chat, text=TEST_TEXT, reply_markup=app_markup())
        status = outcome(reply)

        def finish(s):
            user = s["users"].get(chat)
            if user and user.get("test", {}).get("at") == now:
                user["test"]["status"] = status
                if status == "blocked":
                    blocked(user)
        await self.vault.change(finish)
        return status == "accepted", TEST_NOTICES[status]

    async def remove_pin(self, chat, mid):
        # Omitting message_id unpins someone else's latest message. Never do that.
        if type(mid) is not int or mid <= 0:
            return True
        reply = await self.telegram("unpinChatMessage", chat_id=chat, message_id=mid)
        return reply.get("ok") is True

    async def set_pin(self, chat, enabled):
        if not enabled:
            self._pin_text.pop(chat, None)
            mid = await self.vault.change(lambda s: detach_card(s["users"].get(chat, {})))
            if not await self.remove_pin(chat, mid):
                return False, "Updates stopped. If the card is still pinned, unpin it in Telegram."
            return True, "Chat card updates off."

        now = int(self.clock())

        def reserve(s):
            user = s["users"].setdefault(chat, account())
            pending = user.get("pin_pending")
            if pending and pending + PENDING_TIMEOUT > now:
                return "busy"
            if user.get("pin_id") and not pending:
                return "already"
            if user.get("pin_at", 0) + PIN_INTERVAL > now:
                return "cooldown"
            user.update(pin_at=now, pin_pending=now)
            return "new"

        result = await self.vault.change(reserve)
        if result == "already":
            return True, "Your chat card is already active. Use /unpin to stop it."
        if result in ("busy", "cooldown"):
            return False, "Pin requested recently. Check your chat or try again shortly."

        # A timed-out pin can resume with its own saved message ID, never a third-party message.
        mid = self.vault.state["users"][chat].get("pin_id")
        resuming = bool(mid)
        text = self.card(chat)
        if not mid:
            reply = await self.telegram("sendMessage", chat_id=chat, text=text,
                                        disable_notification=True, reply_markup=app_markup())
            mid = message_id(reply)

            def remember(s):
                user = s["users"].get(chat)
                if not user or user.get("pin_pending") != now:
                    return False
                if mid:
                    user["pin_id"] = mid
                else:
                    detach_card(user)
                    user["pin_status"] = outcome(reply)
                    if user["pin_status"] == "blocked":
                        user["enabled"] = False
                return True

            if not await self.vault.change(remember):
                return False, "Pin request cancelled."
            if not mid:
                return False, "Could not send the card. Open the bot chat and send /start."

        reply = await self.telegram("pinChatMessage", chat_id=chat, message_id=mid,
                                    disable_notification=True)
        pinned = reply.get("ok") is True

        def finish(s):
            user = s["users"].get(chat)
            if not user or user.get("pin_pending") != now or user.get("pin_id") != mid:
                return False
            user.pop("pin_pending")
            if pinned:
                user["pin_status"] = "active"
            else:
                detach_card(user)
                user["pin_status"] = outcome(reply)
                if user["pin_status"] == "blocked":
                    user["enabled"] = False
            return True

        if not await self.vault.change(finish):
            # /stop or /delete won while Telegram was processing this request.
            if pinned and self.vault.state["users"].get(chat, {}).get("pin_id") != mid:
                await self.remove_pin(chat, mid)
            return False, "Pin request cancelled."
        if not pinned:
            return False, "Telegram didn’t confirm the pin. Use the in-app pin instead."
        if resuming or self.card(chat) != text:
            await self.refresh_pins(only=chat)
        self._pin_text[chat] = self.card(chat)
        return True, "Chat card pinned. It updates while your scanner is active."

    async def refresh_pins(self, only=None, targets=None):
        """Edit only bot-created, explicitly requested private chat cards, only for the requested sessions."""
        changes = {}
        for chat in list(self.vault.state["users"] if targets is None else targets):
            user = self.vault.state["users"].get(chat, {})
            mid = user.get("pin_id")
            if (not mid or user.get("pin_pending") or not self.permits(chat)
                    or (only is not None and only != chat)):
                continue
            if self._cooldown.get(chat, 0) > self.clock():
                continue

            async def update_card():
                return await self.telegram("editMessageText", chat_id=chat, message_id=mid,
                                           text=self.card(chat),
                                           reply_markup=app_markup())

            reply = await update_card()
            delay = reply.get("retry_after")
            if delay:
                self._cooldown[chat] = self.clock() + delay
            if delay and delay <= 5 and only is not None:
                await asyncio.sleep(delay)
                state = await self.vault.read(force=True)
                if state["users"].get(chat, {}).get("pin_id") != mid:
                    continue
                reply = await update_card()
            if reply.get("code") == 403:
                self.live.watch(chat, False)
            if reply.get("ok") or reply.get("unchanged"):
                status = "active"
            elif reply.get("code") == 400:
                status = "missing"
            else:
                status = outcome(reply)
            if status != user.get("pin_status"):
                changes[chat] = (mid, status)

        def finish(s):
            for chat, (mid, status) in changes.items():
                user = s["users"].get(chat)
                if user and user.get("pin_id") == mid:
                    if status == "blocked":
                        blocked(user)
                    elif status == "missing":
                        detach_card(user)
                    user["pin_status"] = status
        if changes:
            await self.vault.change(finish)

    def card(self, chat):
        text = card_text(self.live.snapshot(chat), active=chat in self.live.active())
        return text + journal.pin_text(self.vault.state["users"].get(chat, {}))

    async def save_limit(self):
        def update(s):
            s["auth_block"] = self.feed_identity if self.feed.blocked else None
            s["paused_until"] = math.ceil(self.feed.retry_at)
        if self.vault.configured:
            await self.vault.change(update)

    async def set_watch(self, chat, enabled):
        if not enabled:
            self.live.watch(chat, False)
            return True, "Signal banners stopped. The open Mini App still scans."
        await self.vault.change(lambda s: set_subscription(s, chat, True, self.clock()))
        self.live.watch(chat, True)
        return True, ("Telegram banners on for 5 min. At most one every 15 seconds. "
                      "Check expiry; delivery can lag. /quiet stops them.")

    async def _banner(self, chat):
        """New session opt-in only. Never broadcast to legacy subscribers or other viewers."""
        now = self.clock()
        call = self.live.window.view(int(now * 1000))["call"]
        user = self.vault.state["users"].get(chat)
        if (not call or not self.live.watch_until(chat) or not self.permits(chat)
                or not user or not user["enabled"] or call["expires_ms"] - now * 1000 < 3250
                or self._last_banner.get(chat, 0) + BANNER_GAP > now
                or self._cooldown.get(chat, 0) > now):
            return False
        self._last_banner[chat] = now
        reply = await self.telegram("sendMessage", chat_id=chat, text=signal_text(call),
                                    reply_markup={"inline_keyboard": [[app_button()],
                                        [{"text": "Stop banners", "callback_data": "menu:quiet"}]]})
        status = outcome(reply)
        if reply.get("code") == 429:
            self._cooldown[chat] = self.clock() + reply.get("retry_after", 30)
        if status == "blocked":
            self.live.watch(chat, False)

        def finish(s):
            target = s["users"].get(chat)
            if not target:
                return
            target["delivery"] = {"at": int(now), "status": status,
                                  "slot": call["issued_ms"] // 1000}
            accepted = status == "accepted"
            s["sent" if accepted else "failed"] += 1
            if accepted:
                target["received"] += 1
            elif status == "blocked":
                blocked(target)
        await self.vault.change(finish)
        return True

    async def dispatch(self, active, left):
        # Slow Telegram or storage calls are never awaited by the sampling loop.
        async with self._deliver_lock:
            now = self.clock()
            for cache in (self._last_banner, self._cooldown, self._pin_time):
                for key, value in list(cache.items()):
                    if value + 360 < now:
                        del cache[key]
            targets = set()
            for chat in active | left:
                user = self.vault.state["users"].get(chat)
                if not user or not self.permits(chat):
                    continue
                if chat in active and self.live.watch_until(chat):
                    if await self._banner(chat):
                        # Avoid two Telegram operations in the same second.
                        self._pin_time[chat] = self.clock()
                if user.get("pin_id") and not user.get("pin_pending"):
                    targets.add(chat)
            for chat in targets:
                gap = self._pin_time.get(chat, 0) + 1.1 - self.clock()
                if gap > 0:
                    await asyncio.sleep(gap)
                text = self.card(chat)
                if self._pin_text.get(chat) == text:
                    continue
                self._pin_time[chat] = self.clock()
                await self.refresh_pins(targets={chat})
                if self._cooldown.get(chat, 0) <= self.clock():
                    self._pin_text[chat] = text

    async def receive(self, update):
        callback = update.get("callback_query")
        message = (callback.get("message") if callback else update.get("message")) or {}
        sender = (callback or message).get("from") or {}
        target = message.get("chat") or {}
        chat = str(target.get("id", ""))
        uid = update.get("update_id")
        if (type(uid) is not int or target.get("type") != "private" or
                not chat.isdecimal() or str(sender.get("id")) != chat or not self.permits(chat)):
            return
        if callback:
            action = (callback.get("data") or "").removeprefix("menu:")
            if action not in {"signals", "history", "watch", "quiet", "test", "start", "stop",
                              "account", "stats", "help", "settings"}:
                action = "menu"
            if action != "test":
                await self.telegram("answerCallbackQuery", callback_query_id=callback.get("id"))
        else:
            text = (message.get("text") or "").strip()
            if not text.startswith("/"):
                return
            action = text[1:].split("@", 1)[0].split(" ", 1)[0].lower()

        # A legacy /delete message used to clear only settings. Never quietly
        # delete a personal ledger when the user meant to reset the bot.
        erase_all = action == "delete" and (message.get("text") or "").strip().lower().split()[1:] == ["all"]

        def apply(s):
            if uid in s["updates"]:
                return False, None
            s["updates"] = (s["updates"] + [uid])[-128:]
            mid = None
            if action == "delete":
                if not erase_all and s["users"].get(chat, {}).get(journal.KEY):
                    return True, "confirm-journals"
                mid = s["users"].pop(chat, {}).get("pin_id")
            elif action in ("start", "stop"):
                mid = set_subscription(s, chat, action == "start", self.clock())
            return True, mid

        try:
            fresh, mid = await self.vault.change(apply)
        except StorageError:
            # A settings outage must not lock viewers out of the Render scanner.
            if action in ("quiet", "delete", "stop"):
                self.live.watch(chat, False)
            if action in ("start", "app", "menu", "signals", "history", "help", "quiet", "stats", "signalscore"):
                text = (score_text(self.live.snapshot(chat)) if action == "signalscore" else
                        "Your trade history is unavailable. Please try /stats again shortly." if action == "stats" else
                        "EUR/USD OTC · 5s\nSaved settings are unavailable. The live scanner works independently.")
                await self.telegram("sendMessage", chat_id=chat, text=text,
                    reply_markup=app_markup())
                return
            raise
        if not fresh:
            return
        if mid == "confirm-journals":
            await self.telegram("sendMessage", chat_id=chat, text=(
                "To delete all settings, pending entries and both trade histories permanently, "
                "send /delete all. To remove one trade or clear just one mode, use My trades in the Mini App."),
                reply_markup=app_markup())
            return
        if action in ("stop", "delete", "quiet"):
            self.live.watch(chat, False)
        if action in ("stop", "delete", "unpin", "pin"):
            self._pin_text.pop(chat, None)
        if action == "delete":
            for key in list(self.live.viewers):
                if key[0] == chat:
                    self.live.leave(*key)
            for cache in (self._cooldown, self._last_banner, self._pin_time):
                cache.pop(chat, None)
        removed = await self.remove_pin(chat, mid)
        if action == "test":
            _, notice = await self.test_alert(chat)
            if callback:
                await self.telegram("answerCallbackQuery", callback_query_id=callback.get("id"), text=notice)
            return
        if action in ("pin", "unpin"):
            _, notice = await self.set_pin(chat, action == "pin")
        if action in ("watch", "quiet"):
            _, notice = await self.set_watch(chat, action == "watch")

        user = self.vault.state["users"].get(chat, account())
        watching = bool(self.live.watch_until(chat))
        view = self.live.snapshot(chat)
        if action == "signals":
            text = self.card(chat)
        elif action == "history":
            text = history_text(view)
        elif action in ("watch", "quiet", "pin", "unpin"):
            text = notice
        elif action == "stats":
            text = journal.stats_text(user)
        elif action == "signalscore":
            text = (score_text(view) + "\n\nCurrent Render session\n"
                    f"Price samples: {view['samples']:,} · Checks: {view['checks']:,} · "
                    f"Signals: {view['signals']:,}")
        elif action in ("account", "settings"):
            status = "ON" if watching else "OFF"
            pin = "Pinned" if user.get("pin_id") else "Off"
            text = (f"Signal banners: {status}\nChat card: {pin}\n"
                    "Use /watch for 5 minutes of banners, /quiet to stop, or /pin for one updating card.")
        elif action in ("terms", "privacy"):
            text = PUBLIC_URL + "/" + action
        elif action == "help":
            text = HELP
        elif action == "delete":
            text = "Settings and both trade histories deleted. Close any open scanner to end viewing."
        elif action == "stop":
            text = "Banners stopped and the chat card disabled. Close the Mini App to finish scanning."
        else:
            text = ("TraderGPT · EUR/USD OTC · 5s\n\n"
                    "Open the scanner for live HIGHER or LOWER calls. It starts automatically "
                    "and keeps checking as new prices arrive.\n\n"
                    "Try Always on Top if Telegram supports picture-in-picture, or /pin for a live chat card. "
                    "/watch enables temporary Telegram banners when you switch apps.\n"
                    "My trades logs a direction without placing an order. After 5s, confirm Win, Loss or Tie. "
                    "Use /stats for your results, /signalscore for bot estimates.")
        if not removed:
            text += "\nIf a card is still pinned, unpin it manually in Telegram."
        await self.telegram("sendMessage", chat_id=chat, text=text, reply_markup=menu(watching))
