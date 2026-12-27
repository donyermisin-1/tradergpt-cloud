"""Render runtime. Automatic EUR/USD OTC analysis, plus Telegram notifications."""
from __future__ import annotations

import asyncio
import hmac
import json
import logging
import re
import time
from urllib.parse import parse_qsl

import httpx

from activity import (PENDING_TIMEOUT, PIN_INTERVAL, TEST_INTERVAL, account, card_text, current,
                      detach_card, history_text, preserve_last, record, set_subscription, summary)
from deployment import PUBLIC_URL
import market
from vault import Vault, derive, StorageError

# Never log Telegram HTTP URLs: the token appears in the path.
logging.getLogger("httpx").setLevel(logging.WARNING)
logging.getLogger("httpcore").setLevel(logging.WARNING)

COMMANDS = {
    "start": "Start or resume EUR/USD OTC alerts",
    "signals": "Latest 30-minute check",
    "history": "Recent signals and expiry times",
    "test": "Send a clearly labeled test notification",
    "pin": "Pin an updating card in this chat",
    "unpin": "Stop and unpin the bot’s card",
    "app": "Open TraderGPT",
    "settings": "Notification preferences",
    "stats": "Checks and deliveries",
    "account": "Subscription status",
    "stop": "Pause alerts",
    "menu": "Open the menu",
    "help": "How it works",
    "privacy": "Privacy policy",
    "terms": "Terms of service",
    "delete": "Delete your subscription"
}
HELP = ("EUR/USD OTC only · Pocket Option\n"
        "Render checks completed 30-minute candles twice an hour. No laptop or extension needed. "
        "Only aligned trend, momentum and candle direction generate alerts. WAIT means no alert. "
        "This is an experimental rule, not a prediction guarantee. It never places trades.\n\n"
        + "\n".join(f"/{cmd} — {desc}" for cmd, desc in COMMANDS.items()))


def app_button():
    return {"text": "Open TraderGPT", "web_app": {"url": PUBLIC_URL + "/app"}}


def menu(enabled):
    return {"inline_keyboard": [
        [app_button()],
        [{"text": "Latest check", "callback_data": "menu:signals"},
         {"text": "History", "callback_data": "menu:history"}],
        [{"text": "Test alert", "callback_data": "menu:test"},
         {"text": "Pause alerts" if enabled else "Enable alerts",
          "callback_data": "menu:stop" if enabled else "menu:start"}],
        [{"text": "Stats", "callback_data": "menu:stats"},
         {"text": "My account", "callback_data": "menu:account"},
         {"text": "Help", "callback_data": "menu:help"}]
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
    def __init__(self, token, client, allowed=frozenset(), api_key="", clock=time.time):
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
        self._scan_lock = asyncio.Lock()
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
                if type(delay) is int and 0 < delay <= 30:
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
                "type": "web_app", "text": "Open App", "web_app": {"url": PUBLIC_URL + "/app"}})
            commands = await self.telegram("setMyCommands", commands=[
                {"command": name, "description": desc} for name, desc in COMMANDS.items()])
            self.menu_ok = bool(button.get("ok") and commands.get("ok"))

    async def bootstrap(self):
        async def load():
            try:
                await self.vault.read()
            except StorageError:
                pass  # First-ever deployment must pair before the first scan.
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
        text = card_text(self.vault.state, self.clock())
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
        if resuming or card_text(self.vault.state, self.clock()) != text:
            await self.refresh_pins(only=chat)
        return True, "Chat card pinned. It updates after each check."

    async def refresh_pins(self, only=None):
        """Edit only bot-created, explicitly requested private chat cards, including on WAIT."""
        changes = {}
        for chat in list(self.vault.state["users"]):
            user = self.vault.state["users"].get(chat, {})
            mid = user.get("pin_id")
            if (not mid or user.get("pin_pending") or not self.permits(chat)
                    or (only is not None and only != chat)):
                continue
            async def update_card():
                return await self.telegram("editMessageText", chat_id=chat, message_id=mid,
                                           text=card_text(self.vault.state, self.clock()),
                                           reply_markup=app_markup())

            reply = await update_card()
            delay = reply.get("retry_after")
            if delay and delay <= 5:
                await asyncio.sleep(delay)
                state = await self.vault.read(force=True)
                if state["users"].get(chat, {}).get("pin_id") != mid:
                    continue
                reply = await update_card()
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
            if action not in {"signals", "history", "test", "start", "stop", "account", "stats", "help", "settings"}:
                action = "menu"
            if action != "test":
                await self.telegram("answerCallbackQuery", callback_query_id=callback.get("id"))
        else:
            text = (message.get("text") or "").strip()
            if not text.startswith("/"):
                return
            action = text[1:].split("@", 1)[0].split(" ", 1)[0].lower()

        def apply(s):
            if uid in s["updates"]:
                return False, None
            s["updates"] = (s["updates"] + [uid])[-128:]
            mid = None
            if action == "delete":
                mid = s["users"].pop(chat, {}).get("pin_id")
            elif action in ("start", "stop"):
                mid = set_subscription(s, chat, action == "start", self.clock())
            return True, mid

        fresh, mid = await self.vault.change(apply)
        if not fresh:
            return
        removed = await self.remove_pin(chat, mid)
        if action == "test":
            # A callback toast gives feedback without another chat notification.
            _, notice = await self.test_alert(chat)
            if callback:
                await self.telegram("answerCallbackQuery", callback_query_id=callback.get("id"), text=notice)
            return
        if action in ("pin", "unpin"):
            _, notice = await self.set_pin(chat, action == "pin")
        state = self.vault.state
        user = state["users"].get(chat, account())
        status = "ON" if user["enabled"] else "OFF"
        if action == "signals":
            text = card_text(state, self.clock())
        elif action == "history":
            text = history_text(state, self.clock())
        elif action in ("pin", "unpin"):
            text = notice
        elif action == "stats":
            text = (f"EUR/USD OTC · 30m\nValid evaluations: {state['evaluations']} / {state['checks']}\n"
                    f"Directional alerts: {state['signals']}\nTelegram accepted for you: {user['received']}\n"
                    "No verified win rate.")
        elif action in ("account", "settings"):
            text = f"EUR/USD OTC alerts: {status}\n/start to resume · /stop to pause\nTelegram accepted: {user['received']}"
        elif action in ("terms", "privacy"):
            text = PUBLIC_URL + "/" + action
        elif action == "help":
            text = HELP
        elif action == "delete":
            text = "Subscription deleted. Send /start to subscribe again."
        elif action == "stop":
            text = "Alerts and chat card updates paused. Send /start to resume alerts."
        else:
            text = (f"TraderGPT · EUR/USD OTC only\nTelegram alerts: {status}\n"
                    "Checks at :01 and :31 UTC. WAIT is silent. /history shows recent signals.\n"
                    "Use /test to check delivery or /pin to pin a live card. No laptop needed.\n"
                    "Experimental signals only. This bot does not place trades.")
        if not removed:
            text += "\nIf a card is still pinned, unpin it manually in Telegram."
        await self.telegram("sendMessage", chat_id=chat, text=text, reply_markup=menu(user["enabled"]))

    async def run(self):
        async with self._scan_lock:
            now = int(self.clock())
            slot = market.bucket(now)

            def reserve(s):
                if s["claim"] >= slot:
                    return "duplicate"
                preserve_last(s)
                s["claim"] = slot
                s["last_clock"] = now
                if s["auth_block"] == self.feed_identity:
                    s["latest"] = market.wait(slot, "Feed authorization required", now)
                    return "paused"
                if s["paused_until"] > now:
                    s["latest"] = market.wait(slot, "Feed quota paused", now)
                    return "paused"
                s["latest"] = market.wait(slot, "Checking the new interval", now)
                return "claimed"

            result = await self.vault.change(reserve)
            if result != "claimed":
                if result == "paused":
                    await self.refresh_pins()
                return result, slot
            signal = await market.scan(self.client, slot, self.api_key, self.clock)

            def finalize(s):
                if s["claim"] != slot:
                    return []
                s["checks"] += 1
                s["latest"] = signal
                entry = record(signal)
                s["recent"] = (s["recent"] + [entry])[-48:]
                s["auth_block"] = self.feed_identity if signal.get("authorization_required") else None
                if signal["reason"] == "Feed quota reached":
                    s["paused_until"] = (signal["checked_at"] + signal["retry_after"]
                                         if signal.get("retry_after") else (slot // 86400 + 1) * 86400)
                if signal["valid"]:
                    s["evaluations"] += 1
                if not signal["side"]:
                    return []
                s["signals"] += 1
                s["last_signal"] = entry
                return [c for c, u in s["users"].items() if u["enabled"] and self.permits(c)]

            recipients = await self.vault.change(finalize)
            if recipients:
                await self.notify(recipients, signal)
            await self.refresh_pins()
            return "checked", slot

    async def notify(self, recipients, signal):
        # The committed slot is the outbox claim: never retry an uncertain send.
        attempts = {}
        for chat in recipients:
            if not 0 <= self.clock() - signal["slot"] <= market.MAX_LAG:
                break
            user = self.vault.state["users"].get(chat)
            if not user or not user["enabled"] or not self.permits(chat):
                continue
            params = {"chat_id": chat, "text": summary(signal), "reply_markup": app_markup()}
            res = await self.telegram("sendMessage", **params)
            # Telegram explicitly rejected a rate-limited request. Retry only
            # this definite non-delivery and only if the alert is still fresh.
            delay = res.get("retry_after")
            if delay and self.clock() + delay - signal["slot"] < market.MAX_LAG:
                await asyncio.sleep(delay)
                state = await self.vault.read(force=True)
                if (state["users"].get(chat, {}).get("enabled") and
                        0 <= self.clock() - signal["slot"] <= market.MAX_LAG):
                    res = await self.telegram("sendMessage", **params)
            attempts[chat] = {"at": int(self.clock()), "slot": signal["slot"], "status": outcome(res)}
            if len(recipients) > 1:
                await asyncio.sleep(.06)

        def count(s):
            for chat, attempt in attempts.items():
                accepted = attempt["status"] == "accepted"
                s["sent" if accepted else "failed"] += 1
                user = s["users"].get(chat)
                if not user:
                    continue
                user["delivery"] = attempt
                if accepted:
                    user["received"] += 1
                elif attempt["status"] == "blocked":
                    blocked(user)
        if attempts:
            await self.vault.change(count)
