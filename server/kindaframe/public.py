"""Away mode: the frame endpoint for the internet, on its own port (SPEC.md §2, chosen direction A).

The LAN app (settings page, previews, uploads, /healthz) listens on 8787 and is never routed
through the tunnel. This module's app answers on a *separate* port (8788 by default) that only
the Cloudflare tunnel reaches; it serves exactly one thing, GET /frame.png, and only to requests
signed with the shared key:

    X-KF-Time: <unix seconds>
    X-KF-Sig:  hex(HMAC-SHA256(key, "GET\\n" + path + "?" + raw_query + "\\n" + time))

The key itself never travels, so it can't leak even if TLS is intercepted (KOReader's https may
not verify certificates). A signature is accepted once, within +-MAX_SKEW seconds. Anything else
gets a bare 404 (wrong path) or 401 (bad/old/replayed signature), before any rendering work.

Port dispatch happens at the ASGI level on the *listening* port (scope["server"]), not on headers,
so a request on the public port can never reach the LAN app.
"""

from __future__ import annotations

import hashlib
import hmac
import threading
import time
from typing import Callable

from fastapi import FastAPI, Request
from fastapi.responses import Response

MAX_SKEW = 600  # seconds of clock difference tolerated between Kindle and server
PUBLIC_PORT = 8788


def canonical(method: str, path: str, query: str, ts: str) -> bytes:
    return f"{method.upper()}\n{path}?{query}\n{ts}".encode()


def sign(key: str, method: str, path: str, query: str, ts: str) -> str:
    return hmac.new(key.encode(), canonical(method, path, query, ts), hashlib.sha256).hexdigest()


class ReplayGuard:
    """Remembers accepted signatures for the skew window, so a captured request can't be replayed."""

    def __init__(self, clock: Callable[[], float] = time.time):
        self._clock = clock
        self._seen: dict[str, float] = {}
        self._lock = threading.Lock()

    def first_use(self, sig: str) -> bool:
        now = self._clock()
        with self._lock:
            for s, t in list(self._seen.items()):
                if now - t > 2 * MAX_SKEW:
                    del self._seen[s]
            if sig in self._seen:
                return False
            self._seen[sig] = now
            return True


def verify(request: Request, key: str, guard: ReplayGuard, clock: Callable[[], float] = time.time) -> bool:
    ts = request.headers.get("x-kf-time", "")
    sig = request.headers.get("x-kf-sig", "").lower()
    if not ts.isdigit() or len(sig) != 64:
        return False
    if abs(clock() - int(ts)) > MAX_SKEW:
        return False
    expected = sign(key, request.method, request.url.path, request.url.query, ts)
    if not hmac.compare_digest(expected, sig):
        return False
    return guard.first_use(sig)


def create_public_app(lan_app: FastAPI, key: str, clock: Callable[[], float] = time.time) -> FastAPI:
    """Signed GET /frame.png only, sharing the LAN app's renderer and pre-render cache."""
    if len(key) < 32:
        raise ValueError("KF_PUBLIC_KEY must be at least 32 characters")
    from .app import frame_response

    guard = ReplayGuard(clock)
    app = FastAPI(title="kinda-frame-public", docs_url=None, redoc_url=None, openapi_url=None)

    @app.get("/frame.png")
    def frame(request: Request):
        if not verify(request, key, guard, clock):
            return Response(status_code=401)
        st = lan_app.state
        resp = frame_response(request, st.renderer, st.cache, st.status)
        resp.headers["X-Frame-Route"] = "away"
        return resp

    @app.api_route("/{path:path}", methods=["GET", "POST", "PUT", "DELETE", "PATCH", "HEAD", "OPTIONS"])
    def everything_else(path: str):
        return Response(status_code=404)

    return app


def dispatch(lan_app, public_app, public_port: int = PUBLIC_PORT):
    """One ASGI app for two listening sockets: requests to `public_port` go to the public app."""

    async def app(scope, receive, send):
        if scope["type"] in ("http", "websocket"):
            server = scope.get("server") or (None, None)
            if public_app is not None and server[1] == public_port:
                return await public_app(scope, receive, send)
            if public_app is None and server[1] == public_port:  # no key configured: refuse
                if scope["type"] == "http":
                    await send({"type": "http.response.start", "status": 404, "headers": []})
                    await send({"type": "http.response.body", "body": b""})
                return
        return await lan_app(scope, receive, send)  # LAN app also handles lifespan

    return app
