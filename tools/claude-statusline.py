#!/usr/bin/env python3
"""Claude Code status line that also sends plan usage to the kinda-frame daily board.

Claude Code runs this on every status update with a JSON snapshot on stdin (docs: statusline,
"Available data"). It prints one short line, e.g.

    Opus 5.5 · ctx 37% · 5h 23% → 18:00 · week 41%

and, at most once a minute, POSTs the rate limits, context use and session cost to the frame
server's /api/usage, signed with the away-mode key (server: kindaframe/public.py). The upload runs
in a detached child, so a slow or offline network never delays the status line.

Setup (once per machine):
    mkdir -p ~/.config/kinda-frame && chmod 700 ~/.config/kinda-frame
    printf 'url=https://frame.<domain>\\nkey=<KF_PUBLIC_KEY>\\n' > ~/.config/kinda-frame/push.conf
    chmod 600 ~/.config/kinda-frame/push.conf
and in ~/.claude/settings.json:
    "statusLine": {"type": "command", "command": "python3 /path/to/claude-statusline.py"}

To keep an existing status line, chain it: anything after the script is run as the real status
line (same JSON on stdin) and its output is printed instead of ours:
    "command": "python3 /path/to/claude-statusline.py bash ~/.claude/statusline-command.sh"

Stdlib only. Without push.conf it just prints the line.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import os
import re
import socket
import subprocess
import sys
import time
import urllib.request
from datetime import datetime
from pathlib import Path

CONF = Path(os.environ.get("KF_PUSH_CONF", Path.home() / ".config/kinda-frame/push.conf"))
STAMP = Path(os.environ.get("XDG_CACHE_HOME", Path.home() / ".cache")) / "kinda-frame/usage-push"
EVERY_S = 60


def line(d: dict) -> str:
    parts = []
    model = (d.get("model") or {}).get("display_name")
    if model:
        parts.append(model)
    ctx = (d.get("context_window") or {}).get("used_percentage")
    if ctx is not None:
        parts.append(f"ctx {ctx:.0f}%")
    limits = d.get("rate_limits") or {}
    five, week = limits.get("five_hour") or {}, limits.get("seven_day") or {}
    if five.get("used_percentage") is not None:
        s = f"5h {five['used_percentage']:.0f}%"
        if five.get("resets_at"):
            s += " → " + datetime.fromtimestamp(five["resets_at"]).strftime("%H:%M")
        parts.append(s)
    if week.get("used_percentage") is not None:
        parts.append(f"week {week['used_percentage']:.0f}%")
    return " · ".join(parts)


def read_conf() -> dict | None:
    try:
        conf = dict(re.findall(r"^\s*(\w+)\s*=\s*(\S+)\s*$", CONF.read_text(), re.M))
    except OSError:
        return None
    return conf if conf.get("url", "").startswith("https://") and len(conf.get("key", "")) >= 32 else None


def due() -> bool:
    try:
        return time.time() - STAMP.stat().st_mtime >= EVERY_S
    except OSError:
        return True


def push(d: dict, conf: dict) -> None:
    payload = {k: d[k] for k in ("model", "rate_limits", "context_window", "cost") if k in d}
    payload["source"] = re.sub(r"[^A-Za-z0-9._-]", "-", socket.gethostname())[:40] or "unknown"
    body = json.dumps(payload).encode()
    path, ts = "/api/usage", str(int(time.time()))
    canonical = f"POST\n{path}?\n{ts}\n{hashlib.sha256(body).hexdigest()}".encode()
    sig = hmac.new(conf["key"].encode(), canonical, hashlib.sha256).hexdigest()
    req = urllib.request.Request(conf["url"].rstrip("/") + path, data=body, method="POST", headers={
        "Content-Type": "application/json", "X-KF-Time": ts, "X-KF-Sig": sig,
        "User-Agent": "kinda-frame-usage/1",
    })
    urllib.request.urlopen(req, timeout=15).close()


def main() -> None:
    raw = sys.stdin.buffer.read()
    try:
        d = json.loads(raw)
    except ValueError:
        d = None
    if len(sys.argv) > 1:  # chained: the other status line decides what's shown
        try:
            r = subprocess.run(sys.argv[1:], input=raw, capture_output=True, timeout=10)
            sys.stdout.buffer.write(r.stdout)
            sys.stdout.flush()
        except (OSError, subprocess.SubprocessError):
            pass
    elif d is not None:
        print(line(d), flush=True)
    if not isinstance(d, dict):
        return
    conf = read_conf()
    if not conf or not due():
        return
    STAMP.parent.mkdir(parents=True, exist_ok=True)
    STAMP.touch()  # claim this minute before forking, so parallel status updates don't all push
    if os.fork() == 0:  # child: detach from Claude Code and upload
        try:
            os.setsid()
            devnull = os.open(os.devnull, os.O_RDWR)
            for fd in (0, 1, 2):
                os.dup2(devnull, fd)
            push(d, conf)
        except Exception:  # noqa: BLE001 - best effort; the next minute tries again
            pass
        os._exit(0)


if __name__ == "__main__":
    main()
