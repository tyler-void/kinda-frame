"""Claude Code usage for the daily board: plan limits and context, pushed by a status-line script.

Claude Code hands its status-line command a JSON snapshot on every update; `tools/claude-statusline.py`
forwards the parts we show here (at most once a minute) to POST /api/usage:

    {"source": "<hostname>", "model": {"display_name": ...},
     "rate_limits": {"five_hour": {"used_percentage": 23.5, "resets_at": <epoch>}, "seven_day": {...}},
     "context_window": {"used_percentage": 37, "context_window_size": 200000},
     "cost": {"total_cost_usd": 1.23}}

A second sender, `tools/push-ccusage.py` (a timer on each machine), adds what ccusage reads from
the local Claude Code session logs (list-price cost and tokens, no API involved):

    {"source": "<hostname>", "ccusage": {"today": {"cost_usd": 13.78, "tokens": 15253328},
                                         "week": {...}, "block": {..., "ends_at": <epoch>},
                                         "months": {"2026-11": {"cost_usd": ..., "tokens": ...}, ...}}}

Months are kept here per machine (the highest total seen for each), because Claude Code deletes
old session logs (cleanupPeriodDays, 30 days by default) and ccusage can only count what's left.
"This year" adds up the stored months.

The 5-hour and weekly limits belong to the account, so the newest snapshot that has them wins,
whichever machine sent it. Context is per session: the newest snapshot's. Costs are per machine
(each reads its own logs), so the board adds them up. Nothing else is kept.
"""

from __future__ import annotations

import json
import os
import re
import threading
from datetime import datetime
from pathlib import Path

FILE = "usage.json"
MAX_SOURCES = 8
STALE_S = 6 * 3600  # older snapshots no longer say anything about "now"
_lock = threading.Lock()


class UsageError(ValueError):
    pass


def _pct(v) -> float | None:
    if isinstance(v, bool) or not isinstance(v, (int, float)):
        return None
    return round(min(100.0, max(0.0, float(v))), 1)


def _epoch(v) -> int | None:
    if isinstance(v, bool) or not isinstance(v, (int, float)) or not 1e9 < v < 1e10:
        return None
    return int(v)


def normalize(payload, now: float) -> dict:
    """Keep only the fields the board shows, validated. Raises UsageError."""
    if not isinstance(payload, dict):
        raise UsageError("send a JSON object")
    source = payload.get("source")
    if not isinstance(source, str) or not re.fullmatch(r"[A-Za-z0-9._-]{1,40}", source):
        raise UsageError("source must be a short host name")
    snap: dict = {"source": source, "at": int(now)}
    limits = payload.get("rate_limits")
    if isinstance(limits, dict):
        for window in ("five_hour", "seven_day"):
            w = limits.get(window)
            if isinstance(w, dict) and _pct(w.get("used_percentage")) is not None:
                snap[window] = {"pct": _pct(w["used_percentage"]), "resets_at": _epoch(w.get("resets_at"))}
    ctx = payload.get("context_window")
    if isinstance(ctx, dict) and _pct(ctx.get("used_percentage")) is not None:
        size = ctx.get("context_window_size")
        snap["context"] = {"pct": _pct(ctx["used_percentage"]),
                           "size": int(size) if isinstance(size, int) and 0 < size < 10**8 else None}
    model = payload.get("model")
    name = model.get("display_name") if isinstance(model, dict) else None
    if isinstance(name, str) and name.strip():
        snap["model"] = name.strip()[:40]
    cc = payload.get("ccusage")
    if isinstance(cc, dict):
        out = {}
        for period in ("today", "week", "block"):
            v = cc.get(period)
            if not isinstance(v, dict):
                continue
            usd, tokens = v.get("cost_usd"), v.get("tokens")
            if isinstance(usd, (int, float)) and not isinstance(usd, bool) and 0 <= usd < 1e7:
                entry = {"usd": round(float(usd), 2)}
                if isinstance(tokens, int) and 0 <= tokens < 10**13:
                    entry["tokens"] = tokens
                if period == "block" and _epoch(v.get("ends_at")):
                    entry["ends_at"] = _epoch(v.get("ends_at"))
                out[period] = entry
        months = cc.get("months")
        if isinstance(months, dict):
            kept = {}
            for period, v in list(months.items())[:36]:
                if not (isinstance(period, str) and re.fullmatch(r"20\d\d-(0[1-9]|1[0-2])", period) and isinstance(v, dict)):
                    continue
                usd, tokens = v.get("cost_usd"), v.get("tokens")
                if isinstance(usd, (int, float)) and not isinstance(usd, bool) and 0 <= usd < 1e8:
                    kept[period] = {"usd": round(float(usd), 2),
                                    "tokens": tokens if isinstance(tokens, int) and 0 <= tokens < 10**14 else 0}
            if kept:
                snap["months"] = kept  # merged into the stored history by record()
        if out:
            out["at"] = int(now)
            snap["ccusage"] = out
    cost = payload.get("cost")
    usd = cost.get("total_cost_usd") if isinstance(cost, dict) else None
    if isinstance(usd, (int, float)) and not isinstance(usd, bool) and 0 <= usd < 1e6:
        snap["session_usd"] = round(float(usd), 2)
    if any(k in snap for k in ("five_hour", "seven_day", "context")):
        snap["sl_at"] = int(now)  # when the status-line part was last fresh (ccusage has its own "at")
    return snap


def load(state_dir: Path) -> dict:
    try:
        data = json.loads((Path(state_dir) / FILE).read_text())
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def record(state_dir: Path, snap: dict) -> None:
    with _lock:
        data = load(state_dir)
        # Merge per machine: the status line and ccusage sender each update their own fields.
        old = data.get(snap["source"])
        if not isinstance(old, dict):
            old = {}
        new = {**old, **snap}
        if "months" in snap:  # history: a month's total only grows, even after its logs are deleted
            months = dict(old.get("months") or {})
            for period, v in snap["months"].items():
                if v["usd"] >= months.get(period, {}).get("usd", -1):
                    months[period] = v
            new["months"] = dict(sorted(months.items())[-36:])
        data[snap["source"]] = new
        if len(data) > MAX_SOURCES:  # drop the machines heard from longest ago
            for name in sorted(data, key=lambda s: data[s].get("at", 0))[: len(data) - MAX_SOURCES]:
                del data[name]
        path = Path(state_dir) / FILE
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(".tmp")
        tmp.write_text(json.dumps(data, sort_keys=True))
        os.replace(tmp, path)


def _ago(seconds: float) -> str:
    m = int(seconds // 60)
    if m < 1:
        return "just now"
    if m < 60:
        return f"{m} min ago"
    return f"{m // 60} h {m % 60:02d} min ago"


def summary(state_dir: Path, now: datetime) -> dict | None:
    """What the board shows, or None when nothing recent was pushed (the block is then left out)."""
    t = now.timestamp()
    snaps = [s for s in load(state_dir).values() if isinstance(s, dict) and t - s.get("at", 0) < STALE_S]
    if not snaps:
        return None
    snaps.sort(key=lambda s: s.get("at", 0), reverse=True)
    out: dict = {"updated": _ago(t - snaps[0]["at"]), "source": snaps[0]["source"]}
    # Limits and context come from status lines: newest status line first, not newest push of any kind.
    sl = sorted((s for s in snaps if t - s.get("sl_at", 0) < STALE_S), key=lambda s: s["sl_at"], reverse=True)
    for window, label, short in (("five_hour", "5-hour limit", "5-hour"), ("seven_day", "Weekly limit", "Week")):
        s = next((s for s in sl if window in s), None)
        if not s:
            continue
        w = s[window]
        reset = w.get("resets_at")
        if reset is not None and reset <= t:
            out[window] = {"label": label, "short": short, "pct": None, "reset": "reset since last update"}
            continue
        when = None
        if reset is not None:
            r = datetime.fromtimestamp(reset, now.tzinfo)
            when = r.strftime("%H:%M") if r.date() == now.date() else r.strftime("%a %H:%M")
        out[window] = {"label": label, "short": short, "pct": w["pct"], "reset": f"resets {when}" if when else ""}
    latest = sl[0] if sl else {}
    if "context" in latest:
        c = latest["context"]
        n = c.get("size")
        size = (f" of {n / 1e6:g}M" if n >= 10**6 else f" of {n // 1000}k") if n else ""
        out["context"] = {"label": "Context", "short": "Context", "pct": c["pct"],
                          "reset": f"{latest.get('model', 'session')}{size.replace(' of ', ' · ')}"}
    if "session_usd" in latest:
        out["session_usd"] = latest["session_usd"]
    # Costs: add up each machine's latest ccusage numbers (their logs don't overlap).
    cc = [s for s in snaps if isinstance(s.get("ccusage"), dict) and t - s["ccusage"].get("at", 0) < STALE_S]
    if cc:
        def total(period: str) -> tuple[float, int] | None:
            entries = [s["ccusage"][period] for s in cc if period in s["ccusage"]]
            if period == "block":  # a finished block no longer counts
                entries = [e for e in entries if e.get("ends_at", t + 1) > t]
            if not entries:
                return None
            return sum(e["usd"] for e in entries), sum(e.get("tokens", 0) for e in entries)

        def fmt(label: str, short: str, v: tuple[float, int]) -> dict:
            usd, tokens = v
            tok = (f"{tokens / 1e9:.2f}B" if tokens >= 1e9 else f"{tokens / 1e6:.1f}M" if tokens >= 1e6
                   else f"{tokens / 1e3:.0f}k")
            return {"label": label, "short": short, "usd": f"${usd:,.2f}", "dollars": f"${usd:,.0f}", "tokens": tok,
                    "value": f"${usd:,.2f} · {tok} tokens"}

        costs = []
        for period, label, short in (("block", "This 5 h", "5 h"), ("today", "Today", "Today"), ("week", "This week", "Week")):
            v = total(period)
            if v:
                costs.append(fmt(label, short, v))
        # Month and year from the stored history of every machine heard from (old ones included).
        month, year = now.strftime("%Y-%m"), now.strftime("%Y-")
        history = [s.get("months") or {} for s in load(state_dir).values() if isinstance(s, dict)]
        for label, short, match in (("This month", "Month", lambda m: m == month),
                                    ("This year", "Year", lambda m: m.startswith(year))):
            entries = [v for h in history for m, v in h.items() if match(m)]
            if entries:
                costs.append(fmt(label, short, (sum(e["usd"] for e in entries), sum(e["tokens"] for e in entries))))
        if costs:
            out["costs"] = costs
            out["cost_sources"] = len(cc)
    if not any(k in out for k in ("five_hour", "seven_day", "context", "costs")):
        return None
    return out
