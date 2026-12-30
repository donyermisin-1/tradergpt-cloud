"""Telegram plain text views. Never display historical directions as new signals."""
from datetime import datetime, timezone

TEST_INTERVAL = 60
PIN_INTERVAL = 20
PENDING_TIMEOUT = 60


def stamp(ms):
    return datetime.fromtimestamp(ms / 1000, timezone.utc).strftime("%H:%M:%S")


def label(side):
    return {1: "HIGHER", -1: "LOWER", 0: "SCANNING"}[side]


def span(call):
    return f"{stamp(call['issued_ms'])} → {stamp(call['expires_ms'])} UTC"


def signal_text(call):
    arrow = "↗" if call["side"] > 0 else "↘"
    return (f"{arrow} {label(call['side'])} · EUR/USD OTC · 5s\n"
            f"{span(call)}\n{call['reason']}\n"
            "Experimental. Ignore after the end time.")


def card_text(view, *, active=True):
    if active and view["call"]:
        return signal_text(view["call"])
    heading = "EUR/USD OTC · 5s"
    if not active or view["phase"] == "idle":
        status = "Scanner idle. Open the Mini App to resume."
    else:
        status = view["reason"]
    rows = view.get("history", [])
    if rows:
        last = rows[0]
        day = datetime.fromtimestamp(last["issued_ms"] / 1000, timezone.utc).strftime("%d %b")
        result = " · " + last["result"].title() if last.get("result") else ""
        status += f"\n\nPrevious call · {day}{result}\n{label(last['side'])} · {span(last)}\nNot a new signal."
    return f"{heading}\n{status}"


def history_text(view):
    rows = view["history"][:8]
    lines = ["EUR/USD OTC · 5s · Recent signals"]
    for call in rows:
        day = datetime.fromtimestamp(call["issued_ms"] / 1000, timezone.utc).strftime("%d %b")
        state = "Active" if call == view["call"] else "Past"
        if call.get("result"):
            state += " · " + call["result"].title()
        lines.append(f"{state} · {day} · {label(call['side'])} · {span(call)}")
    if not rows:
        lines.append("No 5-second calls yet. Open the scanner to start.")
    lines.append("Past signals are not current calls.")
    return "\n\n".join(lines)


def score_text(view):
    s = view["score"]
    n = s["wins"] + s["losses"]
    # Round to a tenth of a point, consistently with the Mini App.
    rate = f"{(s['wins'] * 2000 + n) // (2 * n) / 10:.1f}%" if n else "—"
    period = {"session": "This Render session only", "cached": "Cached totals · sync unavailable",
              "total": "All tracked signals"}[s["scope"]]
    if s["since_ms"]:
        since = datetime.fromtimestamp(s["since_ms"] / 1000, timezone.utc)
        period += since.strftime(" · since %d %b %Y %H:%M UTC")
    pending = " · 1 pending" if s["pending"] else ""
    return (f"EUR/USD OTC · 5s · Signal score\n{period}\n\n"
            f"🟢 Win: {s['wins']:,}    🔴 Loss: {s['losses']:,}\n"
            f"Estimated win rate: {rate} ({n:,} decided)\n"
            f"Ties: {s['ties']:,} · Skipped: {s['skipped']:,}{pending}\n\n"
            "Wins ÷ (wins + losses). Closest fresh sample within 1s of expiry. "
            "Shared by both views. Not broker results or a forecast.")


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
