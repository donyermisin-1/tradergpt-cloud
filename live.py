"""One on-demand data pump per Render instance, independent of the chat/settings store."""
from __future__ import annotations

import asyncio
from contextlib import suppress
import logging
import time

import httpx

import market

LOG = logging.getLogger(__name__)
PRESENCE_SECONDS = 12
WATCH_SECONDS = 300
BANNER_GAP = 15


class Live:
    def __init__(self, feed, clock=time.time, dispatch=None, fault=None):
        self.feed, self.clock = feed, clock
        self.dispatch, self.fault = dispatch, fault
        self.window = market.Window()
        self.viewers, self.watches = {}, {}
        self._changed, self._wake = asyncio.Event(), asyncio.Event()
        self._listeners = set()
        self._pump = self._supervisor = None
        self.serial = 0
        self.closed = False
        self.last_heartbeat = None

    def publish(self):
        self.serial += 1
        self._changed.set()
        self._changed = asyncio.Event()
        self._wake.set()

    def active(self):
        now = self.clock()
        for leases in (self.viewers, self.watches):
            for key, end in list(leases.items()):
                if end <= now:
                    del leases[key]
        return set(self.watches).union(chat for chat, _ in self.viewers)

    def _run(self):
        if self.closed:
            return
        if not self._supervisor or self._supervisor.done():
            self._supervisor = asyncio.create_task(self._manage())
        self._wake.set()

    def touch(self, chat, session):
        # Multiple Telegram windows for one person cannot cancel each other.
        self.active()
        key = (chat, session)
        if key not in self.viewers:
            same = [k for k in self.viewers if k[0] == chat]
            if len(same) >= 8:
                del self.viewers[min(same, key=self.viewers.get)]
        self.viewers[key] = self.clock() + PRESENCE_SECONDS
        self._run()

    def leave(self, chat, session):
        self.viewers.pop((chat, session), None)
        self._wake.set()

    def watch(self, chat, enabled):
        if enabled:
            self.watches[chat] = self.clock() + WATCH_SECONDS
            self._run()
        else:
            self.watches.pop(chat, None)
        self.publish()

    def watch_until(self, chat):
        end = self.watches.get(chat, 0)
        return int(end * 1000) if end > self.clock() else None

    async def changed(self, after, timeout):
        if after != self.serial:
            return
        with suppress(TimeoutError):
            await asyncio.wait_for(self._changed.wait(), timeout)

    def snapshot(self, chat, *, history=True):
        now = int(self.clock() * 1000)
        data = self.window.view(now)
        result = {"symbol": market.SYMBOL, "instrument": market.INSTRUMENT, "period_seconds": 5,
                  "source": self.feed.kind, "server_ms": now, "revision": self.serial,
                  "watch_until_ms": self.watch_until(chat), **data}
        if history:
            result["history"] = list(self.window.history)
        return result

    def _spawn(self, coro):
        async def run():
            try:
                await coro
            except Exception:
                LOG.warning("Optional Telegram delivery or state update failed")
        task = asyncio.create_task(run())
        self._listeners.add(task)
        task.add_done_callback(self._listeners.discard)

    async def _prices(self):
        failures = 0
        while self.active() and not self.closed:
            reason, phase, delay = "Reconnecting to the feed.", "connecting", 1.
            try:
                async for item in self.feed.quotes():
                    if not self.active() or self.closed:
                        return
                    failures = 0
                    self.window.accept(item)
                    self.publish()
            except market.NoData as exc:
                reason = str(exc)
                phase = "blocked" if exc.blocked else "limited" if exc.retry else "delayed"
                delay = max(1, exc.retry)
                if self.fault and (exc.blocked or self.feed.retry_at > self.clock() + 5):
                    self._spawn(self.fault())
            except (ValueError, TypeError, OverflowError, TimeoutError, httpx.HTTPError):
                phase, reason = "delayed", "No reliable price. Reconnecting."
            except Exception:
                LOG.warning("Feed interrupted; clearing the current call")
                phase, reason = "delayed", "Price feed interrupted. Reconnecting."
            self.window.clear(phase, reason)
            self.publish()
            if self.feed.blocked:
                # Rejected credentials are not retried, even after all viewers leave.
                await asyncio.Event().wait()
            failures += 1
            await asyncio.sleep(max(delay, min(30, 2 ** min(5, failures - 1))))

    async def _stop_pump(self):
        if self._pump:
            self._pump.cancel()
            with suppress(asyncio.CancelledError):
                await self._pump
            self._pump = None

    async def _manage(self):
        previous, last_key = set(), None
        try:
            while not self.closed:
                self._wake.clear()
                users = self.active()
                if not users:
                    await self._stop_pump()
                    self.window.clear("idle", "Open the scanner in Telegram.")
                    self.publish()
                    if self.dispatch and previous:
                        self._spawn(self.dispatch(set(), previous))
                    previous = set()
                    if self.active():
                        continue
                    return
                if self._pump is None or self._pump.done():
                    self.window.clear("connecting", "Connecting to Pocket Option prices.")
                    self.publish()
                    self._pump = asyncio.create_task(self._prices())
                view = self.window.view(int(self.clock() * 1000))
                key = (view["phase"], (view["call"] or {}).get("issued_ms"))
                if key != last_key or users != previous:
                    if self.dispatch:
                        self._spawn(self.dispatch(users, previous - users))
                    last_key, previous = key, users
                # Detect expiry even if the upstream or a client has silently stopped.
                with suppress(TimeoutError):
                    await asyncio.wait_for(self._wake.wait(), .25)
        finally:
            await self._stop_pump()

    async def close(self):
        self.closed = True
        self.viewers.clear()
        self.watches.clear()
        if self._supervisor:
            self._supervisor.cancel()
            with suppress(asyncio.CancelledError):
                await self._supervisor
        pending = list(self._listeners)
        for task in pending:
            task.cancel()
        if pending:
            await asyncio.gather(*pending, return_exceptions=True)
