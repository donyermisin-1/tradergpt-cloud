"""TraderGPT on Render: autonomous Pocket Option EUR/USD OTC alerts only."""
from __future__ import annotations

import asyncio
from collections import Counter
from contextlib import asynccontextmanager, suppress
import hashlib
import hmac
import os
from pathlib import Path

from fastapi import FastAPI, Request, HTTPException
from fastapi.responses import FileResponse, JSONResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles
import httpx
from pydantic import BaseModel, ConfigDict, Field, StrictBool

from bot import Bot, account, current, set_subscription, validate_init_data
import market
from deployment import RELEASE, SCAN_SHA256
from vault import StorageError

STATIC = Path(__file__).with_name("static")


@asynccontextmanager
async def lifespan(app):
    async with httpx.AsyncClient(trust_env=False, follow_redirects=False) as client:
        bot = Bot(os.getenv("TELEGRAM_BOT_TOKEN", "").strip(), client,
                  {x.strip() for x in os.getenv("TELEGRAM_CHAT_IDS", "").split(",") if x.strip()},
                  os.getenv("OTCFEED_API_KEY", "").strip())
        app.state.bot = bot
        task = asyncio.create_task(bot.bootstrap())
        try:
            yield
        finally:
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
    return response


@app.exception_handler(StorageError)
async def unavailable(request, error):
    return JSONResponse({"detail": "Subscription store temporarily unavailable"}, status_code=503)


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
    result, slot = await bot.run()
    return {"result": result, "slot": slot, "symbol": market.SYMBOL}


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


def overview(bot):
    s = bot.vault.state
    now = int(bot.clock())
    sig = current(s, now) if bot.vault.ready else market.wait(
        market.bucket(now), "Connecting to subscription storage", 0)
    if sig["checked_at"] and sig["slot"] == market.bucket(now):
        next_scan = sig["expires"] + 60
    else:
        next_scan = market.bucket(now) + 60
        if now - market.bucket(now) > market.MAX_LAG:
            next_scan += market.INTERVAL
    return {
        "symbol": market.SYMBOL, "broker": "Pocket Option", "instrument": market.INSTRUMENT,
        "provider": "OTCFeed", "period_seconds": market.INTERVAL, "algorithm": "trend-4-12",
        "server_time": now, "next_scan": next_scan, "evaluation": sig,
        "bot_username": bot.username,
        "latest_check": s["latest"]["checked_at"] if s.get("latest") else None,
        "checks": s["checks"], "valid_checks": s["evaluations"], "signals": s["signals"],
        "telegram_accepted": s["sent"], "telegram_failed": s["failed"],
        "storage": bot.vault.ready, "telegram": bot.webhook_ok, "orders_enabled": False
    }


@app.get("/health")
async def health(request: Request):
    bot = request.app.state.bot
    s = bot.vault.state
    data = overview(bot)
    return {"ok": True, "release": RELEASE, "mode": "independent-otc", "boot": bot.boot,
            "configured": bool(bot.token), "webhook_verified": bot.webhook_ok, "menu": bot.menu_ok,
            "last_clock": s["last_clock"], "paused_until": s["paused_until"] or None,
            "recent_checks": dict(Counter(row["result"] for row in s["recent"])),
            "recent_slots": len(s["recent"]),
            "active_subscribers": sum(1 for c, u in s["users"].items()
                                      if u["enabled"] and bot.permits(c)),
            "ready": bot.vault.ready and bot.webhook_ok and data["evaluation"]["valid"], **data}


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


@app.post("/api/me")
async def me(request: Request, body: Auth):
    bot = request.app.state.bot
    if body.initData:
        chat, name = authenticate(bot, body)
        state = await bot.vault.read()
        u = state["users"].get(chat, account())
    else:
        chat, name, u = None, "Guest", account()
    return {"user": {"chat": chat, "name": name, **u}, "read_only": not chat, **overview(bot)}


@app.post("/api/settings")
async def settings(request: Request, body: Settings):
    bot = request.app.state.bot
    chat, name = authenticate(bot, body)
    user = await bot.vault.change(lambda s: set_subscription(s, chat, body.enabled, bot.clock()))
    return {"user": {"chat": chat, "name": name, **user}}
