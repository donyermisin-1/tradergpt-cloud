"""TraderGPT on Render: Telegram-only, on-demand EUR/USD OTC five-second scanner."""
from __future__ import annotations

import asyncio
from contextlib import asynccontextmanager, suppress
import hashlib
import hmac
import os
import time
from pathlib import Path

from fastapi import FastAPI, Request, HTTPException, WebSocket, WebSocketDisconnect
from fastapi.responses import FileResponse, JSONResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles
import httpx
from pydantic import BaseModel, ConfigDict, Field, StrictBool, ValidationError

from activity import account, profile, set_subscription
from bot import Bot, validate_init_data
import market
import journal
from deployment import PUBLIC_URL, RELEASE, SCAN_SHA256
from vault import StorageError

STATIC = Path(__file__).with_name("static")


@asynccontextmanager
async def lifespan(app):
    async with httpx.AsyncClient(trust_env=False, follow_redirects=False) as client:
        bot = Bot(os.getenv("TELEGRAM_BOT_TOKEN", "").strip(), client,
                  {x.strip() for x in os.getenv("TELEGRAM_CHAT_IDS", "").split(",") if x.strip()},
                  os.getenv("OTCFEED_API_KEY", "").strip(),
                  stream=os.getenv("OTCFEED_STREAM", "").strip() == "1")
        app.state.bot = bot
        task = asyncio.create_task(bot.bootstrap())
        try:
            yield
        finally:
            await bot.live.close()
            task.cancel()
            with suppress(asyncio.CancelledError):
                await task


app = FastAPI(title="TraderGPT • EUR/USD OTC", lifespan=lifespan,
              docs_url=None, redoc_url=None, openapi_url=None)
app.mount("/static", StaticFiles(directory=STATIC), name="static")


@app.middleware("http")
async def headers(request: Request, call_next):
    if request.method == "POST":
        size = request.headers.get("content-length", "0")
        if not size.isdigit() or len(size) > 7 or int(size) > 100000:
            return JSONResponse({"error": "Too large"}, status_code=413)
    response = await call_next(request)
    response.headers["Cache-Control"] = "no-store"
    response.headers["X-Content-Type-Options"] = "nosniff"
    response.headers["Referrer-Policy"] = "no-referrer"
    response.headers["Permissions-Policy"] = "picture-in-picture=(self), camera=(), microphone=(), geolocation=()"
    return response


@app.exception_handler(StorageError)
async def unavailable(request, error):
    return JSONResponse({"detail": "Saved data temporarily unavailable"}, status_code=503)


@app.get("/")
async def home():
    return RedirectResponse("/app")


@app.get("/app")
async def mini_app():
    return FileResponse(STATIC / "index.html")


@app.get("/terms")
async def terms():
    return FileResponse(STATIC / "terms.html")


@app.get("/privacy")
async def privacy():
    return FileResponse(STATIC / "privacy.html")


def internal(request):
    header = request.headers.get("authorization", "")
    if not header.startswith("Bearer ") or not hmac.compare_digest(
            hashlib.sha256(header[7:].encode()).hexdigest(), SCAN_SHA256):
        raise HTTPException(403, "Unauthorized")
    bot = request.app.state.bot
    if not bot.token:
        raise HTTPException(503, "Bot not configured")
    return bot


@app.get("/internal/pair")
async def pair(request: Request):
    return {"client_hash": internal(request).vault.client_hash}


@app.post("/internal/scan")
async def scheduled_check(request: Request):
    bot = internal(request)
    # Backward-compatible health heartbeat only. It cannot create a viewing
    # session, sample prices or send messages, even if called repeatedly.
    now = int(bot.clock())
    bot.live.last_heartbeat = now
    return {"result": "duplicate" if bot.live.active() else "paused", "slot": now,
            "symbol": market.SYMBOL, "heartbeat_only": True}


@app.post("/telegram/webhook")
async def webhook(request: Request):
    bot = request.app.state.bot
    supplied = request.headers.get("x-telegram-bot-api-secret-token", "").encode()
    if not bot.token or not hmac.compare_digest(supplied, bot.webhook_key.encode()):
        raise HTTPException(403, "Unauthorized")
    try:
        data = await request.json()
        if not isinstance(data, dict):
            raise ValueError
    except ValueError:
        raise HTTPException(400, "Invalid update") from None
    await bot.receive(data)
    return {"ok": True}


@app.post("/v1/signal")
async def old_relay_disabled():
    raise HTTPException(410, "Extension relay retired. Render fetches EUR/USD OTC directly.")


@app.get("/health")
async def health(request: Request):
    bot = request.app.state.bot
    live = bot.live
    view = live.window.view(int(bot.clock() * 1000))
    active = bool(live.active())
    return {"ok": True, "release": RELEASE, "mode": "telegram-otc-5s", "boot": bot.boot,
            "configured": bool(bot.token), "webhook_verified": bot.webhook_ok, "menu": bot.menu_ok,
            "bot_username": bot.username, "storage": bot.vault.ready, "orders_enabled": False,
            "symbol": market.SYMBOL, "instrument": market.INSTRUMENT, "broker": "Pocket Option",
            "provider": "OTCFeed", "source": bot.feed.kind, "period_seconds": market.INTERVAL,
            "algorithm": "rolling-5s", "on_demand": True, "scanning": active,
            "phase": view["phase"] if active else "idle",
            "samples": view["samples"], "checks": view["checks"], "signals": view["signals"],
            "score_tracking": True, "manual_journal": True,
            "decided": live.window.counts["wins"] + live.window.counts["losses"],
            "ties": live.window.counts["ties"], "skipped": live.window.counts["skipped"],
            "feed_live": active and view["phase"] in ("scanning", "signal"),
            "feed_blocked": bot.feed.blocked,
            "paused_until": int(bot.feed.retry_at) if bot.feed.retry_at > bot.clock() else None,
            "ready": bool(bot.token and bot.webhook_ok and bot.menu_ok)}


class Auth(BaseModel):
    model_config = ConfigDict(extra="forbid")
    initData: str = Field(default="", max_length=8192)


class Settings(Auth):
    enabled: StrictBool


def authenticate(bot, body):
    user = validate_init_data(body.initData, bot.token, bot.clock())
    if not user:
        raise HTTPException(401, "Reopen from Telegram")
    chat = str(user["id"])
    if not bot.permits(chat):
        raise HTTPException(403, "Not authorized")
    return chat, str(user.get("first_name") or "Trader")[:60]


def user_view(bot, chat, name):
    user = bot.vault.state["users"].get(chat, account()) if chat else account()
    return profile(user, name, int(bot.clock()))


@app.post("/api/me")
async def me(request: Request, body: Auth):
    bot = request.app.state.bot
    info = {"bot_username": bot.username, "symbol": market.SYMBOL, "period_seconds": 5,
            "server_ms": int(bot.clock() * 1000)}
    if not body.initData:
        return {"read_only": True, **info}
    chat, name = authenticate(bot, body)
    with suppress(StorageError):
        await bot.vault.read()
    user = bot.vault.state["users"].get(chat, {})
    # Never return personal records through the public health or live feed paths.
    books = {mode: journal.view(user, mode) for mode in journal.MODES} if bot.vault.ready else None
    info["server_ms"] = int(bot.clock() * 1000)
    return {"user": user_view(bot, chat, name), "read_only": False, "storage": bot.vault.ready,
            "watch_until_ms": bot.live.watch_until(chat), "journals": books, **info}


class TradeRequest(Auth):
    mode: journal.Mode
    action: journal.Action


@app.post("/api/trades")
async def personal_trades(request: Request, body: TradeRequest):
    bot = request.app.state.bot
    chat, _ = authenticate(bot, body)
    at = int(bot.clock() * 1000)
    old_rate = journal.pin_text(bot.vault.state["users"].get(chat, {}))
    try:
        if isinstance(body.action, journal.Page):
            state = await bot.vault.read()
            book = journal.page(state["users"].get(chat, {}), body.mode, body.action)
        else:
            book = await bot.vault.change(lambda state: journal.apply(
                state, chat, body.mode, body.action, at))
    except journal.Refused as error:
        # A second device, old dialog or delayed request must never overwrite
        # a newer result. Give this signed owner a current copy for review.
        state = await bot.vault.read(force=True)
        book = journal.view(state["users"].get(chat, {}), body.mode)
        return JSONResponse({"book": book, "notice": error.notice,
                             "server_ms": int(bot.clock() * 1000)}, status_code=409)
    user = bot.vault.state["users"].get(chat, {})
    if (body.action.kind in ("confirm", "edit", "clear", "delete")
            and user.get("pin_id") and journal.pin_text(user) != old_rate):
        bot.live.refresh_card(chat)
    return {"book": book, "server_ms": int(bot.clock() * 1000)}


class Poll(Auth):
    session: str = Field(pattern=r"^[0-9a-f]{24}$")
    after: int = Field(default=-1, ge=-1, le=2**52, strict=True)
    last_ms: int = Field(default=0, ge=0, le=2**52, strict=True)
    leave: StrictBool = False


async def update(bot, chat, key, body):
    """The client leaves one request outstanding. A fresh sample releases it immediately."""
    live = bot.live
    if body.leave:
        live.leave(chat, key)
        return {"left": True}
    live.touch(chat, key)
    start = time.monotonic()
    await live.changed(body.after, 1.7)
    last = live.window.history[0]["issued_ms"] if live.window.history else 0
    data = live.snapshot(chat, history=body.last_ms != last or body.after < 0)
    data["held_ms"] = int((time.monotonic() - start) * 1000)
    return data


@app.post("/api/live")
async def live_fallback(request: Request, body: Poll):
    bot = request.app.state.bot
    chat, _ = authenticate(bot, body)
    return await update(bot, chat, "http:" + body.session, body)


@app.websocket("/api/live")
async def live_socket(socket: WebSocket):
    # No tokens or Telegram identity in URLs, logs, local storage or query strings.
    if socket.headers.get("origin") != PUBLIC_URL:
        await socket.close(code=1008)
        return
    bot = socket.app.state.bot
    await socket.accept()
    chat, key = None, object()
    try:
        while True:
            raw = await asyncio.wait_for(socket.receive_text(), 8)
            if len(raw) > 12000:
                raise ValueError
            body = Poll.model_validate_json(raw)
            if not chat:
                chat, _ = authenticate(bot, body)
            elif body.initData or not bot.permits(chat):
                raise ValueError
            result = await update(bot, chat, key, body)
            if body.leave:
                break
            await asyncio.wait_for(socket.send_json(result), 4)
    except (WebSocketDisconnect, TimeoutError, OSError):
        return
    except (HTTPException, ValidationError, KeyError, ValueError, TypeError):
        with suppress(RuntimeError, OSError):
            await socket.close(code=1008)
        return
    finally:
        if chat:
            bot.live.leave(chat, key)
    await socket.close()


@app.post("/api/watch")
async def watch(request: Request, body: Settings):
    bot = request.app.state.bot
    chat, name = authenticate(bot, body)
    ok, notice = await bot.set_watch(chat, body.enabled)
    return {"user": user_view(bot, chat, name), "ok": ok, "notice": notice,
            "server_ms": int(bot.clock() * 1000),
            "watch_until_ms": bot.live.watch_until(chat)}


@app.post("/api/settings")
async def settings(request: Request, body: Settings):
    bot = request.app.state.bot
    chat, name = authenticate(bot, body)
    if not body.enabled:
        bot.live.watch(chat, False)
    mid = await bot.vault.change(lambda s: set_subscription(s, chat, body.enabled, bot.clock()))
    removed = await bot.remove_pin(chat, mid)
    notice = "Use /watch to start temporary Telegram banners." if body.enabled else "Telegram alerts paused."
    if not removed:
        notice = "Alerts paused. If the card is still pinned, unpin it manually in Telegram."
    return {"user": user_view(bot, chat, name), "ok": True, "notice": notice}


@app.post("/api/test")
async def test_alert(request: Request, body: Auth):
    bot = request.app.state.bot
    chat, name = authenticate(bot, body)
    ok, notice = await bot.test_alert(chat)
    return {"user": user_view(bot, chat, name), "ok": ok, "notice": notice}


@app.post("/api/pin")
async def pin(request: Request, body: Settings):
    bot = request.app.state.bot
    chat, name = authenticate(bot, body)
    ok, notice = await bot.set_pin(chat, body.enabled)
    return {"user": user_view(bot, chat, name), "ok": ok, "notice": notice}
