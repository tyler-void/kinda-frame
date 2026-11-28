"""Container entrypoint: `python -m kindaframe.serve`.

Listens on 8787 (LAN: frames, settings page, previews, /healthz) and, when KF_PUBLIC_KEY is set,
on 8788 (away mode: signed frames only, reached by the Cloudflare tunnel, never published on the
host). One process, one renderer, one pre-render cache for both.
"""

from __future__ import annotations

import logging
import os
import socket

import uvicorn

from .app import create_app
from .public import PUBLIC_PORT, create_public_app, dispatch

log = logging.getLogger("kindaframe")


def _bind(port: int) -> socket.socket:
    s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    s.bind(("0.0.0.0", port))
    s.listen(128)
    s.set_inheritable(True)
    return s


def main() -> None:
    lan = create_app()
    key = os.environ.get("KF_PUBLIC_KEY", "").strip()
    public = create_public_app(lan, key) if key else None
    sockets = [_bind(8787)]
    if public is not None:
        sockets.append(_bind(PUBLIC_PORT))
    config = uvicorn.Config(dispatch(lan, public), log_level="info", server_header=False, proxy_headers=False)
    server = uvicorn.Server(config)
    logging.basicConfig(level=logging.INFO)
    log.info("kinda-frame: LAN :8787%s", f", away :{PUBLIC_PORT} (signed)" if public else ", away mode off")
    server.run(sockets=sockets)


if __name__ == "__main__":
    main()
