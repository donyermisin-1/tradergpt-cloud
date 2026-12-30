"""One on-demand data pump per Render instance, independent of the chat/settings store."""
from __future__ import annotations

import asyncio
from contextlib import suppress
import logging
import secrets
import time

import httpx

import market
from vault import StorageError

LOG = logging.getLogger(__name__)
PRESENCE_SECONDS = 12
WATCH_SECONDS = 300
BANNER_GAP = 15


class SignalScore:
    """Shared signal outcomes. No user, direction, quote, stake or account data."""
    def __init__(self, window, kind, vault):
        self.window = window
        self.vault = vault
        # A different sampling method or strategy must not inherit this rate.
        self.key = "eurusd_otc_5s_score_v1_" + kind
        self.run = secrets.token_hex(12)
        self.saved = dict(window.counts)
        self.writer = None
        self.retry = None
        self.backoff = 20

    def _combined(self, record, counts, since):
        # A lost PUT response can lead to a retry after a successful commit.
        # Add only the increase over this process's last committed counters.
        previous = record.get("runs", {}).get(self.run, {})
        total = {k: record.get(k, 0) + n - previous.get(k, 0) for k, n in counts.items()}
        first = record.get("since_ms")
        total["since_ms"] = min(first, since) if first and since else first or since
        return total

    def view(self):
        record = self.vault.state.get(self.key, {}) if self.vault else {}
        totals = self._combined(record, self.window.counts, self.window.since_ms)
        scope = "total" if self.vault and self.vault.ready else "cached" if record else "session"
        return {**totals, "scope": scope, "pending": self.window.active is not None}

    def schedule(self):
        if (self.vault and self.vault.configured and self.saved != self.window.counts
                and not self.writer and not self.retry):
            self.writer = asyncio.create_task(self._flush())

    def _retry(self):
        self.retry = None
        self.schedule()

    async def _flush(self):
        try:
            while self.saved != self.window.counts:
                counts = dict(self.window.counts)
                since = self.window.since_ms

                def update(state):
                    record = state.get(self.key, {})
                    totals = self._combined(record, counts, since)
                    # Bounded retry markers for rolling deployments, not a log.
                    runs = dict(record.get("runs", {}))
                    runs.pop(self.run, None)
                    runs[self.run] = counts
                    state[self.key] = {**totals, "runs": dict(list(runs.items())[-8:])}

                await self.vault.change(update)
                self.saved = counts
                self.backoff = 20
        except StorageError:
            pass
        except Exception:
            LOG.warning("Could not save signal totals")
        finally:
            self.writer = None
        if self.saved != self.window.counts:
            # The last viewer leaving can be what resolved a call. Retry the
            # encrypted write even while idle, without reopening the feed.
            self.retry = asyncio.get_running_loop().call_later(self.backoff, self._retry)
            self.backoff = min(self.backoff * 2, 300)

    async def close(self):
        if self.retry:
            self.retry.cancel()
            self.retry = None
        self.schedule()
        try:
            if self.writer:
                with suppress(TimeoutError):
                    await asyncio.wait_for(self.writer, 9)
        finally:
            if self.retry:
                self.retry.cancel()
                self.retry = None


class Live:
    def __init__(self, feed, clock=time.time, dispatch=None, fault=None, *, vault=None):
        self.feed, self.clock = feed, clock
        self.dispatch, self.fault = dispatch, fault
        self.window = market.Window()
        self.score = SignalScore(self.window, feed.kind, vault)
        self.viewers, self.watches = {}, {}
        self._changed, self._wake = asyncio.Event(), asyncio.Event()
        self._listeners = set()
        self._pump = self._supervisor = None
        self.serial = 0
        self.closed = False
        self.last_heartbeat = None

    def publish(self):
        self.score.schedule()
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
                  "watch_until_ms": self.watch_until(chat), "score": self.score.view(), **data}
        if history:
            result["history"] = list(self.window.history)
        elif self.window.history and "result" in self.window.history[0]:
            # The top row can settle without a new signal ID. Don't resend all
            # 48 rows or leave the last result waiting for the next direction.
            result["last_result"] = self.window.history[0]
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

    def refresh_card(self, chat):
        """Request an existing private card edit; never start a feed or a banner."""
        if self.dispatch and not self.closed:
            self._spawn(self.dispatch(set(), {chat}))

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
                now = int(self.clock() * 1000)
                if self.window.active and now - self.window.points[-1].at > market.FRESH_MS:
                    self.window.clear("delayed", "Waiting for a fresh quote.")
                    self.publish()
                view = self.window.view(now)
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
        self.window.clear("idle", "Open the scanner in Telegram.")
        await self.score.close()
        pending = list(self._listeners)
        for task in pending:
            task.cancel()
        if pending:
            await asyncio.gather(*pending, return_exceptions=True)
