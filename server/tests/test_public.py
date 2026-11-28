"""Away mode: signed frame endpoint on its own port; nothing else reachable there."""

from __future__ import annotations

import socket
import threading
import time
import urllib.error
import urllib.request

import pytest
import uvicorn
from fastapi.testclient import TestClient

from kindaframe.app import create_app
from kindaframe.public import MAX_SKEW, ReplayGuard, create_public_app, dispatch, sign
from kindaframe.settings_store import ConfigStore

from .conftest import H, W

KEY = "k" * 64
Q = f"w={W}&h={H}&batt=50&orient=left"


def signed_headers(key=KEY, query=Q, ts=None, path="/frame.png"):
    ts = str(int(time.time()) if ts is None else ts)
    return {"X-KF-Time": ts, "X-KF-Sig": sign(key, "GET", path, query, ts)}


@pytest.fixture
def apps(tmp_path):
    base = tmp_path / "config.toml"
    base.write_text('mode = "art"\n')
    lan = create_app(store=ConfigStore(base, tmp_path / "state"))
    return lan, create_public_app(lan, KEY)


@pytest.fixture
def public(apps):
    lan, pub = apps
    return TestClient(dispatch(lan, pub), base_url="http://testserver:8788")


@pytest.fixture
def lan(apps):
    lan, pub = apps
    return TestClient(dispatch(lan, pub), base_url="http://testserver:8787")


def test_signed_request_gets_a_frame(public):
    r = public.get(f"/frame.png?{Q}", headers=signed_headers())
    assert r.status_code == 200 and r.content[:4] == b"\x89PNG"
    assert r.headers["x-frame-route"] == "away" and r.headers["x-frame-orient"] == "left"


@pytest.mark.parametrize("bad", [
    {},                                                    # unsigned
    {"X-KF-Time": "123", "X-KF-Sig": "zz"},                 # garbage
    "wrong-key", "tampered-query", "too-old", "future",
])
def test_bad_signatures_are_refused_before_rendering(public, bad):
    if bad == "wrong-key":
        h = signed_headers(key="x" * 64)
    elif bad == "tampered-query":
        h = signed_headers(query=Q.replace("batt=50", "batt=51"))
    elif bad == "too-old":
        h = signed_headers(ts=int(time.time()) - MAX_SKEW - 5)
    elif bad == "future":
        h = signed_headers(ts=int(time.time()) + MAX_SKEW + 5)
    else:
        h = bad
    assert public.get(f"/frame.png?{Q}", headers=h).status_code == 401


def test_replayed_signature_is_refused(public):
    h = signed_headers()
    assert public.get(f"/frame.png?{Q}", headers=h).status_code == 200
    assert public.get(f"/frame.png?{Q}", headers=h).status_code == 401


@pytest.mark.parametrize("path", ["/settings", "/", "/healthz", "/preview.png?mode=art", "/photos/thumb?name=x"])
def test_nothing_but_frames_on_the_public_port(public, path):
    assert public.get(path).status_code == 404
    assert public.get(path, headers=signed_headers(path=path.split("?")[0])).status_code == 404


def test_settings_cannot_be_changed_through_the_public_port(public):
    r = public.post("/settings", data={"mode": "photo"}, headers={"Origin": "http://testserver:8788"})
    assert r.status_code == 404
    r = public.post("/photos/upload?name=x.jpg", content=b"x", headers={"Origin": "http://testserver:8788"})
    assert r.status_code == 404


def test_lan_port_is_unchanged(lan):
    assert lan.get("/settings").status_code == 200
    assert lan.get(f"/frame.png?{Q}").status_code == 200  # no signature needed at home


def test_public_port_without_a_key_refuses_everything(tmp_path):
    base = tmp_path / "config.toml"
    base.write_text('mode = "art"\n')
    lan_app = create_app(store=ConfigStore(base, tmp_path / "state"))
    c = TestClient(dispatch(lan_app, None), base_url="http://testserver:8788")
    assert c.get(f"/frame.png?{Q}", headers=signed_headers()).status_code == 404
    assert c.get("/settings").status_code == 404


def test_short_keys_are_rejected(apps):
    with pytest.raises(ValueError):
        create_public_app(apps[0], "short")


def test_replay_guard_forgets_after_the_window():
    t = [1000.0]
    g = ReplayGuard(clock=lambda: t[0])
    assert g.first_use("a") and not g.first_use("a")
    t[0] += 2 * MAX_SKEW + 1
    assert g.first_use("b") and g.first_use("a")  # old entry expired


def test_real_sockets_route_by_listening_port(apps):
    """The guarantee relies on scope['server'] being the *listening* port: check with real sockets."""
    lan_app, pub = apps

    def bind():
        s = socket.socket()
        s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        s.bind(("127.0.0.1", 0))
        s.listen(16)
        return s

    s_lan, s_pub = bind(), bind()
    lan_port, pub_port = s_lan.getsockname()[1], s_pub.getsockname()[1]
    server = uvicorn.Server(uvicorn.Config(dispatch(lan_app, pub, public_port=pub_port), log_level="warning"))
    t = threading.Thread(target=server.run, kwargs={"sockets": [s_lan, s_pub]}, daemon=True)
    t.start()
    for _ in range(100):
        if server.started:
            break
        time.sleep(0.05)
    try:
        def status(port, path, headers=None):
            req = urllib.request.Request(f"http://127.0.0.1:{port}{path}", headers=headers or {})
            try:
                return urllib.request.urlopen(req, timeout=20).status
            except urllib.error.HTTPError as e:
                return e.code

        assert status(lan_port, "/settings") == 200
        assert status(pub_port, "/settings") == 404
        assert status(pub_port, f"/frame.png?{Q}") == 401
        assert status(pub_port, f"/frame.png?{Q}", signed_headers()) == 200
    finally:
        server.should_exit = True
        t.join(timeout=10)


def test_canonical_matches_plugin():
    # Same inputs and expected value as plugin spec/away_spec.lua ("builds the same canonical string").
    from kindaframe.public import canonical
    assert canonical("get", "/frame.png", "w=1072&h=1448&batt=50&orient=left", "1795000000") == \
        b"GET\n/frame.png?w=1072&h=1448&batt=50&orient=left\n1795000000"
    # HMAC-SHA256 of that string with key "K"*64: if KOReader's ffi/sha2 is a correct HMAC-SHA256,
    # the plugin's X-KF-Sig is this value (checked end-to-end by the on-device "Test away connection").
    assert sign("K" * 64, "GET", "/frame.png", "w=1072&h=1448&batt=50&orient=left", "1795000000") == \
        __import__("hmac").new(b"K" * 64, b"GET\n/frame.png?w=1072&h=1448&batt=50&orient=left\n1795000000",
                               __import__("hashlib").sha256).hexdigest()
