#!/usr/bin/env python3
"""Send this machine's Claude Code cost totals (from ccusage) to the kinda-frame daily board.

ccusage reads the local Claude Code session logs (~/.claude/projects) and prices them at API list
prices; nothing is fetched from Anthropic. This script asks it for today, this week, the active
5-hour block and each month of this year (the server keeps month totals, so they survive Claude
Code deleting old logs), and POSTs the totals to the frame server's /api/usage, signed with the away-mode key
(same push.conf as tools/claude-statusline.py):

    ~/.config/kinda-frame/push.conf   url=https://frame.<domain>   key=<KF_PUBLIC_KEY>

Run it from a systemd user timer (tools/systemd/kinda-frame-ccusage.{service,timer}), every 5 min.
ccusage's own telemetry ping is switched off. Stdlib only; runs ccusage with npx or bunx, whichever
is installed (or set KF_CCUSAGE to the command).
"""

from __future__ import annotations

import hashlib
import hmac
import json
import os
import re
import shlex
import shutil
import socket
import subprocess
import sys
import time
import urllib.request
from datetime import datetime
from pathlib import Path

CONF = Path(os.environ.get("KF_PUSH_CONF", Path.home() / ".config/kinda-frame/push.conf"))


def ccusage_command() -> list[str]:
    if os.environ.get("KF_CCUSAGE"):
        return shlex.split(os.environ["KF_CCUSAGE"])
    if shutil.which("npx"):
        return ["npx", "-y", "ccusage@latest"]
    if shutil.which("bunx"):
        return ["bunx", "ccusage@latest"]
    raise SystemExit("needs npx or bunx on PATH (or KF_CCUSAGE)")


def ccusage(*args: str):
    env = {**os.environ, "CCUSAGE_TELEMETRY_DISABLED": "1", "NO_COLOR": "1"}
    out = subprocess.run([*ccusage_command(), *args, "--json"], capture_output=True, text=True, timeout=180, env=env, check=True)
    return json.loads(out.stdout)


def epoch(iso: str | None) -> int | None:
    if not iso:
        return None
    return int(datetime.fromisoformat(iso.replace("Z", "+00:00")).timestamp())


def collect() -> dict:
    today = datetime.now().strftime("%Y%m%d")
    out: dict = {}
    days = ccusage("daily", "--since", today).get("daily") or []
    if days:
        out["today"] = {"cost_usd": days[-1]["totalCost"], "tokens": days[-1]["totalTokens"]}
    weeks = ccusage("weekly").get("weekly") or []
    if weeks:
        out["week"] = {"cost_usd": weeks[-1]["totalCost"], "tokens": weeks[-1]["totalTokens"]}
    months = ccusage("monthly", "--since", datetime.now().strftime("%Y0101")).get("monthly") or []
    if months:
        out["months"] = {m["period"]: {"cost_usd": m["totalCost"], "tokens": m["totalTokens"]}
                         for m in months if m.get("period")}
    blocks = [b for b in ccusage("blocks", "--active").get("blocks") or [] if b.get("isActive")]
    if blocks:
        b = blocks[-1]
        out["block"] = {"cost_usd": b["costUSD"], "tokens": b["totalTokens"], "ends_at": epoch(b.get("endTime"))}
    return out


def read_conf() -> dict:
    conf = dict(re.findall(r"^\s*(\w+)\s*=\s*(\S+)\s*$", CONF.read_text(), re.M))
    if not conf.get("url", "").startswith("https://") or len(conf.get("key", "")) < 32:
        raise SystemExit(f"{CONF}: needs url=https://... and key=<at least 32 characters>")
    return conf


def push(conf: dict, payload: dict) -> int:
    body = json.dumps(payload).encode()
    path, ts = "/api/usage", str(int(time.time()))
    canonical = f"POST\n{path}?\n{ts}\n{hashlib.sha256(body).hexdigest()}".encode()
    sig = hmac.new(conf["key"].encode(), canonical, hashlib.sha256).hexdigest()
    req = urllib.request.Request(conf["url"].rstrip("/") + path, data=body, method="POST", headers={
        "Content-Type": "application/json", "X-KF-Time": ts, "X-KF-Sig": sig,
        "User-Agent": "kinda-frame-usage/1",
    })
    with urllib.request.urlopen(req, timeout=20) as r:
        return r.status


def main() -> None:
    conf = read_conf()
    source = re.sub(r"[^A-Za-z0-9._-]", "-", socket.gethostname())[:40] or "unknown"
    totals = collect()
    if not totals:
        print("ccusage: no usage found", file=sys.stderr)
        return
    status = push(conf, {"source": source, "ccusage": totals})
    shown = {k: v for k, v in totals.items() if k != "months"}
    year = sum(v["cost_usd"] for v in totals.get("months", {}).values())
    print(f"sent {source}: " + ", ".join(f"{k} ${v['cost_usd']:.2f}" for k, v in shown.items())
          + f", year ${year:.2f} -> HTTP {status}")


if __name__ == "__main__":
    main()
