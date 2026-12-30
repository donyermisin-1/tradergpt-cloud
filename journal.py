"""Per-account manual trade journals. No market input or order placement."""
from __future__ import annotations

import base64
import json
import secrets
from typing import Annotated, Literal
import zlib

from pydantic import BaseModel, ConfigDict, Field

from activity import account

Mode = Literal["demo", "real"]
Outcome = Literal["win", "loss", "tie"]
MODES = ("demo", "real")
DURATION_MS = 5000
PAGE_SIZE = 12
MAX_ROWS = 10_000
# The shared encrypted Worker snapshot is limited to 600,000 bytes. Reserve
# room for settings, outstanding confirmations and the encryption envelope.
START_BUDGET = 365_000
KEY = "journals_v1"


class Read(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    version: str = Field(pattern=r"^(0|[0-9a-f]{24})$")


class Page(Read):
    kind: Literal["page"]
    offset: int = Field(ge=0, lt=MAX_ROWS, multiple_of=PAGE_SIZE)


class Write(Read):
    request_id: str = Field(pattern=r"^[0-9a-f]{24}$")


class Start(Write):
    kind: Literal["start"]
    side: Literal["up", "down"]
    cents: int = Field(ge=1, le=10_000_000)
    bps: int = Field(ge=0, le=10_000)


class Record(Write):
    id: int = Field(ge=1, le=9_000_000_000_000)


class Result(Record):
    kind: Literal["confirm", "edit"]
    result: Outcome


class Remove(Record):
    kind: Literal["delete", "cancel"]


class Clear(Write):
    kind: Literal["clear"]
    count: int = Field(ge=1, le=MAX_ROWS)


Action = Annotated[Start | Result | Remove | Clear | Page, Field(discriminator="kind")]


class Refused(Exception):
    def __init__(self, notice):
        self.notice = notice


def _pack(rows):
    # Only the encrypted account record contains this compact, bounded list.
    # Never silently roll off a manual entry, unlike public signal history.
    if not rows:
        return ""
    plain = json.dumps(rows, separators=(",", ":")).encode()
    return base64.b64encode(zlib.compress(plain, 3)).decode("ascii")


def _rows(book):
    payload = book.get("rows")
    return json.loads(zlib.decompress(base64.b64decode(payload))) if payload else []


def _book(user, mode):
    return user.get(KEY, {}).get(mode, {})


def net(row):
    _, _, cents, bps, result = row
    if result == "loss":
        return -cents
    return (cents * bps + 5000) // 10_000 if result == "win" else 0


def _entry(row):
    return dict(zip(("id", "side", "cents", "bps", "result"), row))


def _totals(rows):
    sums = {"win": 0, "loss": 0, "tie": 0, "net_cents": 0}
    for entry in rows:
        sums[entry[4]] += 1
        sums["net_cents"] += net(entry)
    return sums


def view(user, mode, offset=0):
    book = _book(user, mode)
    rows = _rows(book)
    if offset and offset >= len(rows):
        raise Refused("History changed. Refresh and try again.")
    pending = book.get("pending")
    return {"mode": mode, "version": book.get("version", "0"),
            **(book.get("totals") or _totals([])),
            "pending": _entry(pending) if pending else None,
            "offset": offset, "entries": [_entry(row) for row in rows[offset:offset + PAGE_SIZE]],
            "more": offset + PAGE_SIZE < len(rows)}


def page(user, mode, action):
    if action.version != _book(user, mode).get("version", "0"):
        raise Refused("History changed. Showing the latest trades.")
    return view(user, mode, action.offset)


def apply(state, chat, mode, action, now_ms):
    """Only called inside Vault.change, never by the feed, a timer or a bot callback."""
    user = state["users"].get(chat, {})
    book = _book(user, mode)
    if book.get("last_request") == action.request_id:
        # A lost HTTP reply after a successful commit. A retry is read-only.
        return view(user, mode)
    if book.get("version", "0") != action.version:
        raise Refused("History changed. Review it before trying again.")

    rows = _rows(book)
    pending = book.get("pending")
    if action.kind == "start":
        if pending:
            raise Refused("Finish or discard your pending trade first.")
        if len(rows) >= MAX_ROWS:
            raise Refused("History is full. Remove an entry before logging another.")
        if len(json.dumps(state, separators=(",", ":"))) > START_BUDGET:
            raise Refused("Journal storage is full. No entry was added.")
        if rows and rows[0][0] >= now_ms:
            raise Refused("The server clock changed. Try again shortly.")
        pending = [now_ms, action.side, action.cents, action.bps, None]
    elif action.kind in ("confirm", "cancel"):
        if not pending or pending[0] != action.id:
            raise Refused("That pending trade is no longer available.")
        if action.kind == "confirm":
            if now_ms < pending[0] + DURATION_MS:
                raise Refused("Wait for the five seconds to finish.")
            rows.insert(0, [*pending[:4], action.result])
        pending = None
    elif action.kind in ("edit", "delete"):
        idx = next((i for i, row in enumerate(rows) if row[0] == action.id), None)
        if idx is None:
            raise Refused("That trade is no longer in your history.")
        if action.kind == "delete":
            rows.pop(idx)
        else:
            rows[idx][4] = action.result
    elif action.kind == "clear":
        if action.count != len(rows):
            raise Refused("The number of trades changed. Review before clearing.")
        rows.clear()  # An unconfirmed entry is not a win, loss or tie.
    else:
        raise Refused("Unknown journal action.")

    # Recompute from the remaining rows even on correction/deletion. Do not
    # trust client totals, carry over a score, or award a result on expiry.
    data = {"version": secrets.token_hex(12), "last_request": action.request_id,
            "pending": pending, "rows": _pack(rows), "totals": _totals(rows)}
    saved = state["users"].setdefault(chat, account())
    saved.setdefault(KEY, {})[mode] = data
    return view(saved, mode)


def _rate(totals):
    n = totals["win"] + totals["loss"]
    if not n:
        return "—"
    return f"{(totals['win'] * 2000 + n) // (2 * n) / 10:.1f}%"


def stats_text(user):
    lines = ["My trades · EUR/USD OTC · 5s"]
    for mode in MODES:
        book = _book(user, mode)
        t = book.get("totals") or _totals([])
        lines.append(f"{mode.title()} · Win rate: {_rate(t)}\n"
                     f"🟢 Win: {t['win']:,}    🔴 Loss: {t['loss']:,}    Tie: {t['tie']:,}"
                     + ("\n1 awaiting confirmation" if book.get("pending") else ""))
    lines.append("Only trades you confirm in My trades. Ties do not affect win rate. "
                 "Use /signalscore for the separate bot estimates.")
    return "\n\n".join(lines)


def pin_text(user):
    # Private pinned card only. No trade amounts, timestamps or directions.
    parts = []
    for mode in MODES:
        totals = _book(user, mode).get("totals")
        if totals and totals["win"] + totals["loss"]:
            parts.append(mode.title() + " " + _rate(totals))
    return "\n\nMy win rate · " + " · ".join(parts) if parts else ""
