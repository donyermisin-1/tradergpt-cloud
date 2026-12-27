"""Pocket Option EUR/USD OTC only. Closed 30m candles, no training or order execution."""
from __future__ import annotations

import math
import statistics
import time

import httpx

SYMBOL = "EUR/USD OTC"
INSTRUMENT = "po.EURUSD_otc"
BROKER = "pocketoption"
INTERVAL = 1800
MAX_LAG = 300
LOOKBACK = 12
BASE = "https://otcfeed.com/v1/"
PARAMS = {"symbol": INSTRUMENT, "broker": BROKER}


class NoData(Exception):
    """Only fixed, non-sensitive reasons should be exposed to clients."""

    def __init__(self, message, **details):
        super().__init__(message)
        self.details = details


def bucket(now):
    return int(now // INTERVAL) * INTERVAL


def number(value):
    return type(value) in (int, float) and math.isfinite(value)


def live_status(payload, now):
    # /quality accepts one symbol. Never fetch a multi-pair market list.
    if (not isinstance(payload, dict) or payload.get("ok") is not True or payload.get("sandbox") or
            payload.get("symbol") != INSTRUMENT or payload.get("broker") != BROKER):
        raise NoData("Market status unavailable")
    if payload.get("status") != "LIVE":
        raise NoData("Market closed or feed not live")
    stamp = payload.get("updated")
    if not number(stamp) or not -5 <= now - stamp <= 30:
        raise NoData("Quote is stale")
    return int(stamp)


def closed_bars(payload, slot):
    if (not isinstance(payload, dict) or payload.get("ok") is not True or
            payload.get("symbol") != INSTRUMENT or payload.get("broker") != BROKER or
            payload.get("market") != "otc" or payload.get("tf") != "30m" or
            payload.get("sandbox") or payload.get("locked") or
            payload.get("tier") not in {"preview", "free", "starter", "pro", "business"}):
        raise NoData("Unverified data source")
    payout = payload.get("payout")
    if payout is not None and (not isinstance(payout, dict) or payout.get("active") is not True):
        raise NoData("Market inactive")
    rows = payload.get("candles")
    if not isinstance(rows, list) or len(rows) < LOOKBACK + 1:
        raise NoData("Waiting for 12 complete bars and a live interval")
    current = rows[-1]
    if (not isinstance(current, dict) or current.get("time") != slot or
            current.get("complete") is not False or current.get("forming") is not True):
        raise NoData("No current interval")
    # Never score the still-changing close. Require exactly adjacent, finished bars.
    bars = rows[-LOOKBACK - 1:-1]
    for i, row in enumerate(bars):
        if (not isinstance(row, dict) or row.get("time") != slot - (LOOKBACK - i) * INTERVAL or
                row.get("complete") is not True or row.get("forming")):
            raise NoData("Gap or incomplete candle", gap_at=slot - (LOOKBACK - i) * INTERVAL)
        values = [row.get(k) for k in ("open", "high", "low", "close")]
        if not all(number(v) and 0 < v < 10 for v in values):
            raise NoData("Invalid candle")
        o, h, low, c = values
        if not low <= min(o, c) <= max(o, c) <= h:
            raise NoData("Inconsistent candle")
    return bars


def evaluate(bars):
    """Deterministic, uncalibrated trend confirmation; no claims of probability."""
    close = [x["close"] for x in bars]
    fast = statistics.fmean(close[-4:])
    slow = statistics.fmean(close)
    typical = statistics.median(b["high"] - b["low"] for b in bars[:-1])
    last = bars[-1]
    span = last["high"] - last["low"]
    body = last["close"] - last["open"]
    if typical <= 0 or span <= 0 or span > typical * 3:
        return 0, "Flat or unusually volatile candle"
    if abs(body) < 0.4 * span or abs(fast - slow) < 0.2 * typical:
        return 0, "Weak candle or sideways trend"
    if fast > slow and close[-1] > fast and close[-1] > close[-4] and body > 0:
        return 1, "Uptrend, positive momentum and a rising close"
    if fast < slow and close[-1] < fast and close[-1] < close[-4] and body < 0:
        return -1, "Downtrend, negative momentum and a falling close"
    return 0, "Trend, momentum and candle disagree"


def wait(slot, reason, now, **extra):
    return {"slot": slot, "expires": slot + INTERVAL, "side": 0, "reason": reason,
            "checked_at": int(now), "valid": False, **extra}


async def request(client, path, params, key=""):
    headers = {"Authorization": "Bearer " + key} if key else {}
    r = await client.get(BASE + path, params=params, headers=headers, timeout=9, follow_redirects=False)
    if r.status_code in (401, 403):
        raise NoData("Feed authorization required", authorization_required=True)
    if r.status_code == 429:
        delay = r.headers.get("retry-after", "")
        if delay.isdecimal() and len(delay) <= 6 and int(delay) > 0:
            raise NoData("Feed quota reached", retry_after=int(delay))
        raise NoData("Feed quota reached")
    if r.status_code != 200 or len(r.content) > 512000:
        raise NoData("Feed temporarily unavailable")
    return r.json()


async def scan(client, slot, api_key="", clock=time.time):
    """One documented public freshness check and at most one candle call per slot."""
    now = clock()
    if not 0 <= now - slot <= MAX_LAG:
        return wait(slot, "Outside the fresh scan window", now)
    try:
        status = await request(client, "quality", PARAMS)
        stamp = live_status(status, clock())
        data = await request(client, "candles", {**PARAMS, "tf": "30m", "limit": LOOKBACK + 1}, api_key)
        now = clock()
        if now - stamp > 30 or not 0 <= now - slot <= MAX_LAG:
            raise NoData("Quote expired while fetching candles")
        bars = closed_bars(data, slot)
        side, reason = evaluate(bars)
        return {"slot": slot, "expires": slot + INTERVAL, "side": side, "reason": reason,
                "checked_at": int(now), "valid": True, "quote_at": stamp,
                "last_closed_at": slot, "bars": len(bars), "tier": data["tier"]}
    except NoData as exc:
        return wait(slot, str(exc), clock(), **exc.details)
    except (ValueError, TypeError, KeyError, OverflowError, httpx.HTTPError):
        return wait(slot, "No reliable feed response", clock())
