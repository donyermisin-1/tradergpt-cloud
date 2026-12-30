"""One instrument, sampled in memory. No broker session, orders or raw quote API."""
from __future__ import annotations

import asyncio
from collections import deque
from dataclasses import dataclass
from email.utils import parsedate_to_datetime
import json
import math
import time

import httpx

SYMBOL = "EUR/USD OTC"
INSTRUMENT = "po.EURUSD_otc"
BROKER = "pocketoption"
INTERVAL = 5
HORIZON_MS = 5_000
FRESH_MS = 2_450
SCORE_TOLERANCE_MS = 1_000
RESULT_FIELDS = {"win": "wins", "loss": "losses", "tie": "ties", "skipped": "skipped"}
BASE = "https://otcfeed.com/v1/"
PARAMS = {"symbol": INSTRUMENT, "broker": BROKER}
# Two current-price snapshots and one freshness request per 3.2 seconds.
# Keep a margin under 60 calls/minute, shared by every active viewer.
SAMPLE_SECONDS = 1.60
REQUEST_LIMIT = 58
SCALE = 1_000_000
TRACE_SIZE = 40


class NoData(Exception):
    def __init__(self, reason, *, retry=0, blocked=False):
        super().__init__(reason)
        self.retry, self.blocked = retry, blocked


@dataclass(frozen=True)
class Sample:
    at: int  # UTC ms when Render observed the price, NOT a broker execution time.
    price: int
    verified: int  # Last source freshness watermark, not a fabricated tick time.


def number(value):
    return type(value) in (float, int) and -1e14 < value < 1e14 and math.isfinite(value)


def verify_identity(payload):
    if (not isinstance(payload, dict) or payload.get("ok") is not True or
            payload.get("symbol") != INSTRUMENT or payload.get("broker") != BROKER or
            payload.get("sandbox") or payload.get("locked") or payload.get("delayed")):
        raise NoData("Cannot verify the Pocket Option feed.")


def verify_status(data, now):
    verify_identity(data)
    if data.get("status") != "LIVE":
        raise NoData("Market closed or feed not live.")
    updated = data.get("updated")
    if not number(updated) or not -0.35 <= now - updated <= 2.5:
        raise NoData("Price updates are delayed.")
    return int(updated * 1000)


def price_of(row, now):
    if (not isinstance(row, dict) or not number(row.get("time")) or
            row["time"] != int(now // 60) * 60):
        raise NoData("Waiting for the current quote.")
    values = [row.get(k) for k in ("open", "high", "low", "close")]
    if not all(number(v) and .25 < v < 4 for v in values):
        raise NoData("Invalid price data.")
    op, high, low, close = values
    if not low <= min(op, close) <= max(op, close) <= high:
        raise NoData("Inconsistent price data.")
    return round(close * SCALE)


def verify_open(data):
    payout = data.get("payout")
    if payout is not None and (not isinstance(payout, dict) or payout.get("active") is not True):
        raise NoData("Market inactive.")


def current_price(data, now):
    """Read the changing last price, never score the one-minute candle itself."""
    verify_identity(data)
    verify_open(data)
    if (data.get("market") != "otc" or data.get("tf") != "1m" or
            data.get("tier") not in ("preview", "free", "starter", "pro", "business")):
        raise NoData("Cannot verify the market.")
    rows = data.get("candles")
    if (not isinstance(rows, list) or len(rows) != 1 or not isinstance(rows[0], dict) or
            rows[0].get("complete") is not False or rows[0].get("forming") is not True):
        raise NoData("Waiting for a live price.")
    return price_of(rows[0], now)


def stream_sample(row, now):
    # The documented single-symbol stream is scoped by the HTTPS request;
    # its event body may omit the symbol/broker. Never accept conflicting ones.
    if (not isinstance(row, dict) or row.get("symbol", INSTRUMENT) != INSTRUMENT or
            row.get("broker", BROKER) != BROKER or row.get("market", "otc") != "otc" or
            row.get("sandbox") or row.get("locked") or row.get("delayed") or
            row.get("complete") or row.get("forming") is False or row.get("ok") is False):
        raise NoData("Cannot verify the stream.")
    verify_open(row)
    t = row.get("at")
    if not number(t) or not -0.35 <= now - t <= 1.9:
        raise NoData("Stream update delayed.")
    return Sample(int(now * 1000), price_of(row, now), int(t * 1000))


def header_int(headers, key):
    raw = headers.get(key, "")
    return int(raw) if raw.isdecimal() and len(raw) <= 12 else None


class Feed:
    """Use the documented current-price preview, or an explicitly enabled licensed stream."""
    def __init__(self, client, key="", stream=False, clock=time.time):
        self.client, self.clock, self.stream = client, clock, stream
        self.headers = {"Authorization": "Bearer " + key} if key else {}
        self.kind = "stream" if stream else "snapshots" if key else "preview"
        self.next_request = self.retry_at = 0.
        self.blocked = False
        self._requests = deque()
        self.index = self.verified = 0

    def gate(self):
        now = self.clock()
        if self.blocked or (self.stream and not self.headers):
            raise NoData("Feed permission required.", blocked=True)
        if self.retry_at > now:
            raise NoData("Feed limit reached. Retrying when available.", retry=self.retry_at - now)
        while self._requests and self._requests[0] <= now - 60:
            self._requests.popleft()
        if len(self._requests) >= REQUEST_LIMIT:
            raise NoData("Feed cooling down.", retry=max(.2, self._requests[0] + 60.1 - now))
        self._requests.append(now)

    def check(self, response):
        status, h, now = response.status_code, response.headers, self.clock()
        if status in (401, 403):
            self.blocked = True
            raise NoData("Feed permission required.", blocked=True)
        minute = header_int(h, "x-ratelimit-remaining")
        day = header_int(h, "x-ratelimit-remaining-day")
        if day == 0:
            reset = header_int(h, "x-ratelimit-reset-day") or (int(now // 86400) + 1) * 86400
            self.retry_at = max(self.retry_at, reset + 1)
        if minute == 0:
            self.retry_at = max(self.retry_at, (header_int(h, "x-ratelimit-reset") or now + 60) + 1)
        if status in (429, 503):
            retry = header_int(h, "retry-after")
            if retry is None and h.get("retry-after"):
                try:
                    retry = math.ceil(parsedate_to_datetime(h["retry-after"]).timestamp() - now)
                except (ValueError, TypeError, OverflowError):
                    pass
            if status == 429 and retry is None and self.retry_at <= now:
                retry = (int(now // 86400) + 1) * 86400 - now
            self.retry_at = max(self.retry_at, now + max(2, retry or 5))
            raise NoData("Feed limit reached." if status == 429 else "Feed unavailable.",
                         retry=self.retry_at - now)
        if status != 200:
            raise NoData("Price feed unavailable.", retry=10)
        if h.get("date"):
            try:
                lag = now - parsedate_to_datetime(h["date"]).timestamp()
            except (ValueError, TypeError, OverflowError):
                raise NoData("Invalid quote timestamp.") from None
            if not -.75 <= lag <= 2.75:
                raise NoData("Price response is stale.")

    async def fetch(self, path, params):
        self.gate()
        headers = self.headers if path == "candles" else {}
        r = await self.client.get(BASE + path, params=params, headers=headers, timeout=1.8,
                                  follow_redirects=False)
        self.check(r)
        if len(r.content) > 128000:
            raise NoData("Invalid quote response.")
        return r.json()

    async def sample(self):
        """One series for the whole service; refreshing the app never resets the limit."""
        await asyncio.sleep(max(0, self.next_request - self.clock()))
        start = self.clock()
        self.next_request = start + SAMPLE_SECONDS
        async with asyncio.timeout(1.9):
            if self.index == 0:
                updated = verify_status(await self.fetch("quality", PARAMS), self.clock())
                if updated <= self.verified:
                    raise NoData("No new price updates.")
                self.verified, self.index = updated, 0
            price = await self.fetch("candles", {**PARAMS, "tf": "1m", "limit": 1})
        now = self.clock()
        if not 0 <= now - start < 1.9 or not -350 <= now * 1000 - self.verified <= 4600:
            raise NoData("Price response is stale.")
        value = current_price(price, now)
        self.index = (self.index + 1) % 2
        return Sample(int(now * 1000), value, self.verified)

    async def quotes(self):
        self.index = 0
        if not self.stream:
            while True:
                yield await self.sample()
        self.gate()
        async with self.client.stream("GET", BASE + "stream", params=PARAMS,
                                      headers=self.headers, follow_redirects=False,
                                      timeout=httpx.Timeout(5, read=20)) as response:
            self.check(response)
            if not response.headers.get("content-type", "").lower().startswith("text/event-stream"):
                raise NoData("Invalid stream type.")
            async for line in response.aiter_lines():
                if len(line) > 8192:
                    raise NoData("Invalid stream response.")
                if not line.startswith("data:"):
                    continue
                item = stream_sample(json.loads(line[5:]), self.clock())
                if item.verified <= self.verified:
                    continue
                self.verified = item.verified
                yield item


def direction(points):
    """Short-horizon momentum heuristic, not a probability or a trading order."""
    moves = [b.price - a.price for a, b in zip(points, points[1:])]
    moving = [x for x in moves if x]
    if not moves or not moves[-1] or len(moving) < 2:
        return 0, "Waiting for a fresh price move."
    net = sum(moving)
    distance = sum(map(abs, moving))
    side = (net > 0) - (net < 0)
    agree = sum(1 for d in moving if side * d > 0)
    if (abs(net) < 10 or moves[-1] * side <= 0 or agree * 3 < len(moving) * 2 or
            abs(net) * 100 < distance * 50):
        return 0, "Mixed movement in the last 5 seconds."
    if max(map(abs, moving)) * 100 > distance * 88:
        return 0, "Isolated jump. Checking the next price."
    word = "up" if side == 1 else "down"
    return side, f"{agree} of {len(moving)} price moves went {word}."


def movement_band(delta):
    """A coarse signed activity band, never a quote or a reversible price delta."""
    if not delta:
        return 0
    size = abs(delta)
    band = 1 + (size >= 15) + (size >= 35) + (size >= 75)
    return band if delta > 0 else -band


class Window:
    """Continuous analysis with a single, non-overlapping five-second call."""
    def __init__(self):
        self.points = deque(maxlen=128)
        self.trace = deque(maxlen=TRACE_SIZE)
        self.history = deque(maxlen=48)
        self.samples = self.checks = self.signals = 0
        self.start = self.evidence = 0
        self.active = None
        self._entry = None
        self.counts = dict.fromkeys(RESULT_FIELDS.values(), 0)
        self.since_ms = None
        self.clear("idle", "Open the scanner in Telegram.")

    def _finish(self, result, offset=None):
        """Resolve at most once. Prices are transient, never part of a public call."""
        if self.active is None:
            return
        self.counts[RESULT_FIELDS[result]] += 1
        self.history[0] = {**self.active, "result": result, "offset_ms": offset}
        self.active = self._entry = None

    def _settle(self, item):
        if not self.active or item.at < self.active["expires_ms"]:
            return
        # Wait for real observations to bracket expiry. Use time alone to
        # choose the nearer sample, with the earlier one winning a time tie.
        # Never interpolate a price or move the expiry to the next signal.
        target = self.active["expires_ms"]
        end = min((self.points[-1], item), key=lambda p: abs(p.at - target))
        offset = end.at - target
        if abs(offset) > SCORE_TOLERANCE_MS:
            self._finish("skipped")
            return
        delta = (end.price - self._entry) * self.active["side"]
        self._finish("win" if delta > 0 else "loss" if delta < 0 else "tie", offset)

    def clear(self, phase, reason):
        # A feed gap, a rejected quote, or the last viewer leaving cannot
        # be bridged by a later session, and is never counted as a loss.
        self._finish("skipped")
        self.points.clear()
        self.trace.clear()
        self.start = self.evidence = 0
        self.active = None
        self.phase, self.reason = phase, reason

    def accept(self, item):
        t = item.at
        if self.points:
            prev = self.points[-1]
            if t <= prev.at or item.verified < prev.verified:
                self.clear("delayed", "The price clock changed. Rechecking.")
                return
            if t - prev.at > FRESH_MS:
                self.clear("warming", "Collecting fresh samples.")
        if not self.points:
            self.start = t
            self.evidence = t
        elif item.price != self.points[-1].price or item.verified > self.points[-1].verified:
            # Either a changed price or a newer provider watermark confirms a
            # fresh observation. This is not a broker execution timestamp.
            self.evidence = t
        else:
            self.evidence = max(self.evidence, item.verified)
        if t - self.evidence > FRESH_MS:
            self.clear("delayed", "Waiting for a fresh price.")
            return
        self._settle(item)
        # The chart is separate from the scoring window. Only coarse movement
        # bands are shared with signed viewers; a gap starts a new chart.
        delta = item.price - self.points[-1].price if self.points else 0
        self.trace.append((t, movement_band(delta)))
        self.samples += 1
        self.points.append(item)
        # Retain the last observation at or before the left boundary as a
        # baseline. Count only moves observed strictly inside the rolling window.
        while len(self.points) > 1 and self.points[1].at <= t - HORIZON_MS:
            self.points.popleft()
        if t - self.points[0].at < HORIZON_MS or len(self.points) < 4:
            self.phase, self.reason = "warming", "Reading the first 5 seconds of prices."
            return
        self.checks += 1
        side, reason = direction(list(self.points))
        if side and not self.active:
            self.signals += 1
            if self.since_ms is None:
                self.since_ms = t
            self._entry = item.price
            self.active = {"issued_ms": t, "expires_ms": t + HORIZON_MS,
                           "side": side, "reason": reason}
            self.history.appendleft(self.active)
        self.phase, self.reason = "scanning", reason

    def view(self, now):
        latest = self.points[-1].at if self.points else None
        phase, reason, call = self.phase, self.reason, self.active
        fresh = latest + FRESH_MS if latest is not None else None
        if latest is not None and not latest <= now < fresh:
            phase, reason, call = "delayed", "Waiting for a fresh quote.", None
        if call and not call["issued_ms"] <= now < call["expires_ms"]:
            call = None
        if call:
            phase, reason = "signal", call["reason"]
        elif self.active and phase == "scanning":
            reason = "Reading the next price move."
        pts = list(self.points)
        return {"phase": phase, "reason": reason, "call": call, "sample_ms": latest,
                "fresh_until_ms": fresh, "samples": self.samples, "checks": self.checks,
                "signals": self.signals, "warm_ms": min(HORIZON_MS, latest - self.start) if latest else 0,
                "trace": list(self.trace) if phase in ("warming", "scanning", "signal") else [],
                "moves": [(b.price > a.price) - (b.price < a.price) for a, b in zip(pts, pts[1:])][-10:]}
