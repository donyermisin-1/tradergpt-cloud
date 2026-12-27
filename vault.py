"""Authenticated, revisioned, encrypted state on a dedicated Worker/D1 instance."""
from __future__ import annotations

import asyncio
import base64
from copy import deepcopy
import hashlib
import hmac
import json
import time

from cryptography.fernet import Fernet
import httpx

from deployment import CLOCK_URL


def empty():
    return {"users": {}, "updates": [], "latest": None, "last_signal": None, "claim": 0,
            "checks": 0, "evaluations": 0, "sent": 0, "signals": 0, "failed": 0,
            "paused_until": 0, "last_clock": None, "auth_block": None, "recent": []}


def derive(token, purpose):
    return hmac.digest(token.encode("utf-8"), ("tradergpt/cloud/v1/" + purpose).encode(), "sha256")


class StorageError(RuntimeError):
    pass


class Vault:
    def __init__(self, token, client):
        self.client = client
        self.configured = bool(token)
        self._lock = asyncio.Lock()
        key = derive(token, "snapshot-access").hex()
        self.client_hash = hashlib.sha256(key.encode()).hexdigest()
        self._headers = {"Authorization": "Bearer " + key}
        self._cipher = Fernet(base64.urlsafe_b64encode(derive(token, "snapshot-encryption")))
        self.state = empty()
        self.revision = 0
        self.ready = False
        self.synced = 0.0

    async def _request(self, method, **opts):
        if not self.configured:
            raise StorageError("Missing bot credentials")
        try:
            r = await self.client.request(method, CLOCK_URL + "/state", headers=self._headers,
                                          follow_redirects=False, timeout=8, **opts)
            if r.status_code == 409 and method == "PUT":
                return None
            if r.status_code != 200 or len(r.content) > 610000:
                raise StorageError("State service unavailable")
            obj = r.json()
            if not isinstance(obj, dict) or type(obj.get("revision")) is not int:
                raise StorageError("Invalid state response")
            return obj
        except (httpx.HTTPError, ValueError, StorageError):
            self.ready = False
            raise StorageError("Cannot access state") from None

    async def _load(self):
        data = await self._request("GET")
        try:
            rev = data["revision"]
            if rev < self.revision:
                raise ValueError("revision regression")
            if rev == 0 and data["ciphertext"] is None:
                new_state = empty()
            else:
                doc = json.loads(self._cipher.decrypt(data["ciphertext"].encode("ascii")))
                if doc["revision"] != rev or doc["schema"] != 1 or not isinstance(doc["state"]["users"], dict):
                    raise ValueError("invalid state")
                new_state = {**empty(), **doc["state"]}
            self.state = new_state
            self.revision = rev
            self.ready = True
            self.synced = time.monotonic()
        except Exception:
            self.ready = False
            raise StorageError("Cannot verify state; refusing to overwrite it") from None

    async def read(self, force=False):
        async with self._lock:
            if force or not self.ready or time.monotonic() - self.synced > 20:
                await self._load()
            return self.state

    async def change(self, apply):
        """apply is a pure local mutation. Only perform side effects after commit."""
        async with self._lock:
            for retry in range(4):
                if retry or not self.ready or time.monotonic() - self.synced > 20:
                    await self._load()
                draft = deepcopy(self.state)
                result = apply(draft)
                if draft == self.state:
                    return result
                rev = self.revision + 1
                doc = {"schema": 1, "revision": rev, "state": draft}
                payload = self._cipher.encrypt(json.dumps(doc, separators=(",", ":")).encode()).decode()
                update = await self._request("PUT", json={"revision": self.revision, "ciphertext": payload})
                if update is None:
                    continue
                if update["revision"] != rev:
                    self.ready = False
                    raise StorageError("Write was not confirmed")
                self.revision = rev
                self.state = draft
                self.synced = time.monotonic()
                return result
            self.ready = False
            raise StorageError("Conflicting state changes")
