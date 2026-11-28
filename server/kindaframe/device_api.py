"""JSON API for the Kindle's "Frame content" page (KOReader plugin).

    GET  /api/settings   the content settings the Kindle may change, plus the choices
    POST /api/settings   a JSON patch of those keys; validated and saved like the web page's form
    POST /api/usage      a Claude Code usage snapshot for the daily board (usage.py)

Only content choices are exposed: mode, art generators and order, photo order and fit, the mixed
strategy and alternate modes. Calendars, location and time zone stay on the LAN web page (they are
private, and calendar URLs are secrets).

LAN (port 8787): installed on the main app. POSTs must be application/json: a page on another site
can't send that cross-origin without a CORS preflight, which this server never grants (CSRF).
Away (port 8788): the same handlers, mounted by public.py behind the request signature.
"""

from __future__ import annotations

import json
import time
from pathlib import Path

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse

from . import usage
from .config import ALL_GENERATORS, MODES, Config, ConfigError, hhmm
from .render import Renderer
from .settings_store import ConfigStore, deep_merge

MAX_BODY = 4096
# (section, key) pairs a patch may set; None = top level.
EDITABLE = {
    (None, "mode"),
    ("art", "generators"), ("art", "order"),
    ("photo", "order"), ("photo", "fit"),
    ("mixed", "strategy"), ("mixed", "modes"),
}


def settings_json(cfg: Config, renderer: Renderer) -> dict:
    return {
        "mode": cfg.mode,
        "now": renderer.planned_mode(),
        "modes": list(MODES),
        "art": {"generators": list(cfg.art.generators), "all": list(ALL_GENERATORS), "order": cfg.art.order},
        "photo": {"order": cfg.photo.order, "fit": cfg.photo.fit},
        "mixed": {
            "strategy": cfg.mixed.strategy,
            "modes": list(cfg.mixed.modes),
            "schedule": [[hhmm(start), mode] for start, mode in cfg.mixed.schedule],
        },
    }


def patch_overrides(current: dict, patch) -> dict:
    """Merge an API patch into the saved overrides. Raises ConfigError for keys the API doesn't own."""
    if not isinstance(patch, dict) or not patch:
        raise ConfigError("send a JSON object with the settings to change")
    over: dict = {}
    for key, value in patch.items():
        if isinstance(value, dict):
            for sub, v in value.items():
                if (key, sub) not in EDITABLE:
                    raise ConfigError(f"{key}.{sub} can't be changed here")
                if sub in ("generators", "modes") and not (isinstance(v, list) and all(isinstance(x, str) for x in v)):
                    raise ConfigError(f"{key}.{sub} must be a list of names")
                over.setdefault(key, {})[sub] = v
        elif (None, key) in EDITABLE:
            over[key] = value
        else:
            raise ConfigError(f"{key} can't be changed here")
    return deep_merge(current, over)


def read_json(body: bytes):
    if len(body) > MAX_BODY:
        raise ConfigError("request too large")
    try:
        return json.loads(body or b"null")
    except ValueError:
        raise ConfigError("body must be JSON") from None


def get_settings(store: ConfigStore, renderer: Renderer) -> JSONResponse:
    return JSONResponse(settings_json(store.current, renderer), headers={"Cache-Control": "no-store"})


def post_settings(store: ConfigStore, renderer: Renderer, body: bytes) -> JSONResponse:
    try:
        cfg = store.save(patch_overrides(store.overrides(), read_json(body)))
    except ConfigError as e:
        return JSONResponse({"error": str(e)}, status_code=400)
    return JSONResponse(settings_json(cfg, renderer), headers={"Cache-Control": "no-store"})


def post_usage(state_dir: Path, body: bytes) -> JSONResponse:
    try:
        usage.record(state_dir, usage.normalize(read_json(body), time.time()))
    except (ConfigError, usage.UsageError) as e:
        return JSONResponse({"error": str(e)}, status_code=400)
    return JSONResponse({"ok": True})


def _is_json(request: Request) -> bool:
    return request.headers.get("content-type", "").split(";")[0].strip() == "application/json"


def install(app: FastAPI, store: ConfigStore, renderer: Renderer) -> None:
    @app.get("/api/settings")
    def api_get_settings():
        return get_settings(store, renderer)

    @app.post("/api/settings")
    async def api_post_settings(request: Request):
        if not _is_json(request):
            return JSONResponse({"error": "send application/json"}, status_code=415)
        return post_settings(store, renderer, await request.body())

    @app.post("/api/usage")
    async def api_post_usage(request: Request):
        if not _is_json(request):
            return JSONResponse({"error": "send application/json"}, status_code=415)
        return post_usage(store.current.state_dir, await request.body())
