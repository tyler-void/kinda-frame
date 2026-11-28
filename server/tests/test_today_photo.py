"""The daily board's Today slot as a photo: decision, template slot, and the real render + paste."""

from __future__ import annotations

import io
import json
from pathlib import Path

import pytest
from PIL import Image

from kindaframe import boards, config
from kindaframe.boards.base import BoardContext
from kindaframe.boards.daily import board as daily
from kindaframe.imaging import grey16

from .conftest import H, W
from .test_dashboard import _chromium_available, ctx, fake_http, weather_json

SETTINGS_NO_CAL = {"latitude": 52.52, "longitude": 13.4, "location_label": "Home", "calendars": []}


@pytest.mark.parametrize("panel,cals,expected", [
    ("auto", [], True), ("auto", ["http://c/a.ics"], False),
    ("agenda", [], False), ("photo", ["http://c/a.ics"], True),
])
def test_wants_photo(panel, cals, expected):
    assert daily.wants_photo({"today_panel": panel, "calendars": cals}) is expected


def test_build_uses_the_photo_only_when_one_was_picked():
    c = ctx(fake_http)
    assert daily.build(SETTINGS_NO_CAL, c)["panel"] == "agenda"  # nothing picked (no photos)
    c.photo = (2, 7)
    d = daily.build(SETTINGS_NO_CAL, c)
    assert d["panel"] == "photo" and d["photo_caption"] == "photo 3 of 7"
    assert daily.build(dict(SETTINGS_NO_CAL, today_panel="agenda"), c)["panel"] == "agenda"


@pytest.mark.parametrize("w,h", [(W, H), (H, W)])
def test_template_has_an_empty_photo_slot_instead_of_the_agenda(w, h):
    c = ctx(fake_http, w=w, h=h)
    c.photo = (0, 1)
    html = boards.render_html("daily", SETTINGS_NO_CAL, c)
    assert "data-kf-photo" in html and "Fig. 2" in html
    assert "Calendar unavailable" not in html and ">Today<" not in html
    c.photo = None
    html = boards.render_html("daily", SETTINGS_NO_CAL, c)
    assert "data-kf-photo" not in html and "Calendar unavailable" in html


needs_chromium = pytest.mark.skipif(not _chromium_available(), reason="Playwright Chromium not installed")


@pytest.fixture
def photo_cfg(tmp_path):
    photos = tmp_path / "photos"
    photos.mkdir()
    Image.linear_gradient("L").resize((1200, 800)).convert("RGB").save(photos / "sky.jpg")
    return config.parse({"mode": "dashboard", "timezone": "Europe/Berlin", "photo": {"dir": str(photos)},
                         "boards": {"daily": SETTINGS_NO_CAL}}, state_dir=tmp_path / "state")


@needs_chromium
@pytest.mark.parametrize("orient", ["portrait", "left"])
def test_real_render_pastes_a_dithered_photo_into_the_slot(photo_cfg, orient, monkeypatch):
    from kindaframe.render import Renderer

    monkeypatch.setattr(BoardContext, "get", lambda self, url: json.dumps(weather_json()).encode()
                        if url.startswith(daily.OPEN_METEO) else b"")
    r = Renderer(photo_cfg)
    f = r.render(W, H, orient=orient)
    img = Image.open(io.BytesIO(f.png))
    assert img.size == (W, H) and grey16.levels_used(img) <= set(grey16.LEVELS)
    # Find the slot the page reported and check the photo landed there, dithered (many grey levels).
    cw, ch = (W, H) if orient == "portrait" else (H, W)
    page = boards.render_html("daily", SETTINGS_NO_CAL, BoardContext(
        now=__import__("datetime").datetime.now(__import__("zoneinfo").ZoneInfo("Europe/Berlin")),
        tz=__import__("zoneinfo").ZoneInfo("Europe/Berlin"), cache=r.sources, battery=None,
        w=cw, h=ch, orient=orient, photo=(0, 1)))
    _, box = r._html.render_with_box(page, cw, ch, "[data-kf-photo]")
    assert box is not None and box[2] > 300 and box[3] > 100
    view = img if orient == "portrait" else img.transpose(Image.Transpose.ROTATE_90)  # undo the 'left' turn
    x, y, bw, bh = box
    region = view.crop((x + 4, y + 4, x + bw - 4, y + bh - 4))
    assert len(grey16.levels_used(region)) >= 8  # a dithered gradient, not flat paper or banded text greys


@needs_chromium
def test_no_photos_falls_back_to_the_agenda(tmp_path, monkeypatch):
    from kindaframe.render import Renderer

    monkeypatch.setattr(BoardContext, "get", lambda self, url: json.dumps(weather_json()).encode()
                        if url.startswith(daily.OPEN_METEO) else b"")
    cfg = config.parse({"mode": "dashboard", "photo": {"dir": str(tmp_path / "none")},
                        "boards": {"daily": SETTINGS_NO_CAL}}, state_dir=tmp_path / "state")
    f = Renderer(cfg).render(W, H)
    assert f.mode == "dashboard" and Image.open(io.BytesIO(f.png)).size == (W, H)


def test_settings_form_saves_today_panel(tmp_path):
    from fastapi.testclient import TestClient

    from kindaframe.app import create_app
    from kindaframe.settings_store import ConfigStore

    from .test_mixed_settings import ORIGIN, form

    base = tmp_path / "config.toml"
    base.write_text('mode = "art"\n')
    store = ConfigStore(base, tmp_path / "state")
    c = TestClient(create_app(store=store))
    assert c.post("/settings", data=form(today_panel="photo"), headers=ORIGIN).status_code in (200, 303)
    assert store.current.boards["daily"]["today_panel"] == "photo"
    assert c.post("/settings", data=form(today_panel="poster"), headers=ORIGIN).status_code == 400
    assert 'name="today_panel"' in c.get("/settings").text
