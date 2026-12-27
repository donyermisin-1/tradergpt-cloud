"""Render runtime. Automatic EUR/USD OTC analysis, plus Telegram notifications."""
from __future__ import annotations

import asyncio
from datetime import datetime, timezone
import hmac
import json
import logging
import re
import time
from urllib.parse import parse_qsl

import httpx

from deployment import PUBLIC_URL
import market
from vault import Vault, derive, StorageError

# Never log Telegram HTTP URLs: the token appears in the path.
logging.getLogger("httpx").setLevel(logging.WARNING)
logging.getLogger("httpcore").setLevel(logging.WARNING)

COMMANDS = {
    "start": "Start or resume EUR/USD OTC alerts",
    "signals": "Latest 30-minute check",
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


def utc(t):
    return datetime.fromtimestamp(t, timezone.utc).strftime("%H:%M UTC")


def account():
    return {"enabled": False, "received": 0, "joined": None}


def label(side):
    return {1: "HIGHER", -1: "LOWER", 0: "WAIT"}[side]


def current(state, now):
    slot = market.bucket(now)
    last = state.get("latest")
    if not last or last["slot"] != slot or not last["checked_at"] <= now < last["expires"]:
        if now - slot > market.MAX_LAG:
            return market.wait(slot, "No fresh check this interval", 0)
        return market.wait(slot, "Awaiting this half-hour's check", 0)
    if last["reason"] == "Checking the new interval" and now - slot > market.MAX_LAG:
        return market.wait(slot, "Check interrupted; waiting for next interval", 0)
    return last


def summary(signal):
    msg = f"EUR/USD OTC · {label(signal['side'])}\n{signal['reason']}"
    if signal["checked_at"]:
        msg += f"\nChecked {utc(signal['checked_at'])}"
    if signal["valid"]:
        msg += f" · 30m bar closed {utc(signal['slot'])}\nOutlook ends {utc(signal['expires'])}."
    return msg + "\nExperimental alert only. No trade placed."


def app_button():
    return {"text": "Open TraderGPT", "web_app": {"url": PUBLIC_URL + "/app"}}


def menu(enabled):
    return {"inline_keyboard": [
        [app_button()],
        [{"text": "Latest check", "callback_data": "menu:signals"},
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


def set_subscription(state, chat, enabled, now):
    user = state["users"].setdefault(chat, account())
    if user["joined"] is None:
        user["joined"] = datetime.fromtimestamp(now, timezone.utc).date().isoformat()
    user["enabled"] = enabled
    return user.copy()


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
            await self.telegram("answerCallbackQuery", callback_query_id=callback.get("id"))
            action = (callback.get("data") or "").removeprefix("menu:")
            if action not in {"signals", "start", "stop", "account", "stats", "help", "settings"}:
                action = "menu"
        else:
            text = (message.get("text") or "").strip()
            if not text.startswith("/"):
                return
            action = text[1:].split("@", 1)[0].split(" ", 1)[0].lower()

        def apply(s):
            if uid in s["updates"]:
                return False
            s["updates"] = (s["updates"] + [uid])[-128:]
            if action == "delete":
                s["users"].pop(chat, None)
            elif action in ("start", "stop"):
                set_subscription(s, chat, action == "start", self.clock())
            return True

        if not await self.vault.change(apply):
            return
        state = self.vault.state
        user = state["users"].get(chat, account())
        status = "ON" if user["enabled"] else "OFF"
        if action == "signals":
            text = summary(current(state, self.clock()))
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
            text = "Alerts paused. Send /start to resume."
        else:
            text = (f"TraderGPT · EUR/USD OTC only\nTelegram alerts: {status}\n"
                    "Render checks at :01 and :31 UTC. WAIT is silent. No laptop needed.\n"
                    "Experimental signals only. This bot does not place trades.")
        await self.telegram("sendMessage", chat_id=chat, text=text, reply_markup=menu(user["enabled"]))

    async def run(self):
        async with self._scan_lock:
            now = int(self.clock())
            slot = market.bucket(now)

            def reserve(s):
                if s["claim"] >= slot:
                    return "duplicate"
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
                return result, slot
            signal = await market.scan(self.client, slot, self.api_key, self.clock)

            def finalize(s):
                if s["claim"] != slot:
                    return []
                s["checks"] += 1
                s["latest"] = signal
                # Store no prices, chat IDs or actionable old directions in diagnostics.
                s["recent"] = (s["recent"] + [{
                    "slot": slot, "checked_at": signal["checked_at"],
                    "result": ("directional" if signal["side"] else "wait") if signal["valid"]
                              else signal["reason"],
                }])[-48:]
                s["auth_block"] = self.feed_identity if signal.get("authorization_required") else None
                if signal["reason"] == "Feed quota reached":
                    s["paused_until"] = (signal["checked_at"] + signal["retry_after"]
                                         if signal.get("retry_after") else (slot // 86400 + 1) * 86400)
                if signal["valid"]:
                    s["evaluations"] += 1
                if not signal["side"]:
                    return []
                s["signals"] += 1
                return [c for c, u in s["users"].items() if u["enabled"] and self.permits(c)]

            recipients = await self.vault.change(finalize)
            if recipients:
                await self.notify(recipients, signal)
            return "checked", slot

    async def notify(self, recipients, signal):
        # The committed slot is the outbox claim: never retry an uncertain send.
        accepted, blocked, failed = [], [], 0
        for chat in recipients:
            if not 0 <= self.clock() - signal["slot"] <= market.MAX_LAG:
                break
            user = self.vault.state["users"].get(chat)
            if not user or not user["enabled"] or not self.permits(chat):
                continue
            params = {"chat_id": chat, "text": summary(signal),
                      "reply_markup": {"inline_keyboard": [[app_button()]]}}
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
            if res.get("ok") is True and isinstance(res.get("result"), dict) and res["result"].get("message_id"):
                accepted.append(chat)
            else:
                failed += 1
                if res.get("code") == 403:
                    blocked.append(chat)
            if len(recipients) > 1:
                await asyncio.sleep(.06)

        def count(s):
            s["sent"] += len(accepted)
            s["failed"] += failed
            for chat in accepted:
                if chat in s["users"]:
                    s["users"][chat]["received"] += 1
            for chat in blocked:
                if chat in s["users"]:
                    s["users"][chat]["enabled"] = False
        await self.vault.change(count)
