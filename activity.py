"""Shared Mini App and Telegram views. Only normalized check metadata leaves the vault."""
from datetime import datetime, timezone

import market

TEST_INTERVAL = 60
PIN_INTERVAL = 20
PENDING_TIMEOUT = 60


def stamp(t):
    return datetime.fromtimestamp(t, timezone.utc).strftime("%d %b %H:%M UTC")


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


def next_check(signal, now):
    slot = market.bucket(now)
    if signal["checked_at"] or now - slot > market.MAX_LAG:
        slot += market.INTERVAL
    return slot + 60


def record(signal):
    result = ("directional" if signal["side"] else "wait") if signal["valid"] else signal["reason"]
    return {"slot": signal["slot"], "checked_at": signal["checked_at"], "result": result,
            "side": signal["side"] if signal["valid"] else 0, "reason": signal["reason"]}


def history_row(row, latest=None):
    """Older snapshots saved a category but not the sign. Never infer one."""
    slot = row["slot"]
    if ("side" not in row and latest and latest["slot"] == slot
            and latest["checked_at"] == row["checked_at"] and latest["valid"]
            and record(latest)["result"] == row["result"]):
        row = record(latest)
    directional = row["result"] == "directional"
    valid = directional or row["result"] == "wait"
    side = row.get("side") if directional else 0
    if directional and side not in (1, -1):
        side = None
    reason = row.get("reason") or ("Direction not recorded" if directional else
                                   "No direction" if valid else row["result"])
    return {"slot": slot, "checked_at": row["checked_at"], "expires": slot + market.INTERVAL,
            "directional": directional, "side": side, "valid": valid, "reason": reason}


def history(state):
    rows = [history_row(r, state["latest"]) for r in reversed(state["recent"][-48:])]
    last = next((r for r in rows if r["directional"]), None)
    if not last and state.get("last_signal"):
        last = history_row(state["last_signal"])
    return rows, last


def preserve_last(state):
    """Before replacing the previous evaluation, retain any recoverable legacy direction."""
    recent, latest = state["recent"], state["latest"]
    if (recent and "side" not in recent[-1] and latest and latest["valid"]
            and latest["slot"] == recent[-1]["slot"]
            and latest["checked_at"] == recent[-1]["checked_at"]
            and record(latest)["result"] == recent[-1]["result"]):
        recent[-1] = record(latest)
    if not state.get("last_signal"):
        state["last_signal"] = next((r for r in reversed(recent) if r["result"] == "directional"), None)


def summary(signal):
    msg = f"EUR/USD OTC · {label(signal['side'])}"
    if signal["side"]:
        msg += f" · Ends {stamp(signal['expires'])}"
    msg += f"\n{signal['reason']}"
    if signal["checked_at"]:
        msg += f"\nChecked {stamp(signal['checked_at'])}"
    return msg + "\nExperimental alert only. No trade placed."


def history_line(row, now):
    side = label(row["side"]) if row["side"] is not None else "Signal (direction not recorded)"
    end = "Expired" if row["expires"] <= now else "Ends"
    return f"{stamp(row['checked_at'])} · {side} · {end} {stamp(row['expires'])}"


def history_text(state, now):
    rows, last = history(state)
    signals = [r for r in rows if r["directional"]][:6]
    if not signals and last:
        signals = [last]
    lines = ["EUR/USD OTC · Signal history", f"{sum(r['directional'] for r in rows)} signals "
             f"in {len(rows)} recent checks. WAIT checks are silent."]
    if signals:
        lines.extend(history_line(r, now) for r in signals)
    else:
        lines.append("No signals in saved history yet.")
    lines.append("Open the Mini App for all recent checks. Past signals are not current alerts.")
    return "\n\n".join(lines)


def card_text(state, now):
    signal = current(state, now)
    msg = summary(signal)
    if not signal["side"]:
        _, last = history(state)
        if last:
            msg += "\n\nLast signal: " + history_line(last, now)
    due = next_check(signal, now)
    msg += "\nNext check: " + (stamp(due) if due > now else "due now")
    return msg


def account():
    return {"enabled": False, "received": 0, "joined": None}


def detach_card(user):
    user.pop("pin_pending", None)
    user.pop("pin_status", None)
    return user.pop("pin_id", None)


def set_subscription(state, chat, enabled, now):
    user = state["users"].setdefault(chat, account())
    if enabled and user["joined"] is None:
        user["joined"] = datetime.fromtimestamp(now, timezone.utc).date().isoformat()
    user["enabled"] = enabled
    return None if enabled else detach_card(user)


def profile(user, name, now):
    """Whitelist the fields used by the UI. No message ID, update ID or chat ID."""
    def delivery(key):
        item = user.get(key)
        if not item:
            return None
        status = item["status"]
        if status == "pending" and now >= item["at"] + PENDING_TIMEOUT:
            status = "unconfirmed"
        return {"at": item["at"], "status": status, "slot": item.get("slot")}

    pending = user.get("pin_pending")
    pin_status = user.get("pin_status", "off")
    if pending:
        pin_status = "pending" if now < pending + PENDING_TIMEOUT else "unconfirmed"
    return {"name": name, "enabled": user["enabled"], "joined": user["joined"],
            "received": user["received"], "delivery": delivery("delivery"), "test": delivery("test"),
            "pinned": bool(user.get("pin_id") and not pending), "pin_status": pin_status,
            "test_after": user["test"]["at"] + TEST_INTERVAL if user.get("test") else None,
            "pin_after": user["pin_at"] + PIN_INTERVAL if user.get("pin_at") else None}
