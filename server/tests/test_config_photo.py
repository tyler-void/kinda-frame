import random

import pytest

from kindaframe import config, photo
from kindaframe.imaging import grey16

from .conftest import H, W


def test_defaults_are_art_with_all_generators(tmp_path):
    cfg = config.load(tmp_path / "missing.toml")
    assert cfg.mode == "art" and cfg.art.generators == config.ALL_GENERATORS


def test_load_toml(tmp_path):
    p = tmp_path / "c.toml"
    p.write_text('mode = "photo"\n[art]\ngenerators = ["contours"]\norder = "cycle"\n'
                 '[photo]\ndir = "/x"\norder = "sequential"\nfit = "pad"\n')
    cfg = config.load(p)
    assert cfg.mode == "photo" and cfg.art.generators == ("contours",) and cfg.art.order == "cycle"
    assert str(cfg.photo.dir) == "/x" and cfg.photo.order == "sequential" and cfg.photo.fit == "pad"


@pytest.mark.parametrize("data", [
    {"mode": "billboard"},
    {"timezone": "Mars/Olympus"},
    {"dashboard": {"board": "nope"}},
    {"art": {"generators": ["nope"]}},
    {"art": {"generators": []}},
    {"art": {"order": "shuffle"}},
    {"photo": {"fit": "stretch"}},
])
def test_invalid_config_is_rejected(data):
    with pytest.raises(config.ConfigError):
        config.parse(data)


def test_dashboard_config():
    cfg = config.parse({"mode": "dashboard", "timezone": "Asia/Tokyo", "dashboard": {"board": "daily"},
                        "boards": {"daily": {"latitude": 1.5, "longitude": 2.5, "calendars": ["http://x/a.ics"]}}})
    assert cfg.mode == "dashboard" and cfg.timezone == "Asia/Tokyo" and cfg.board == "daily"
    assert cfg.boards["daily"]["latitude"] == 1.5


def test_list_photos_skips_non_images_and_hidden(photo_dir):
    assert [p.name for p in photo.list_photos(photo_dir)] == ["a_portrait.png", "b_landscape.jpg"]


def test_sequential_order_cycles_and_persists(photo_dir, tmp_path):
    cfg = config.PhotoConfig(dir=photo_dir, order="sequential")
    state = tmp_path / "state"
    seen = [photo.pick(cfg, state, random.Random(0))[1] for _ in range(5)]
    assert seen == [0, 1, 0, 1, 0]
    assert (state / "photo_cursor.json").is_file()


def test_empty_folder_raises(tmp_path):
    with pytest.raises(photo.NoPhotos):
        photo.pick(config.PhotoConfig(dir=tmp_path / "none"), tmp_path, random.Random(0))


def test_photo_render_exact_size_on_palette(photo_dir):
    for p in photo.list_photos(photo_dir):
        for mode in ("crop", "pad"):
            img = photo.render(p, W, H, mode)
            assert img.size == (W, H) and grey16.levels_used(img) <= set(grey16.LEVELS)


def test_replaced_generators_map_forward_and_unknown_ones_are_dropped():
    # An existing config naming the old generators keeps working and gets their successors.
    cfg = config.parse({"art": {"generators": ["chladni", "flowfield", "attractor", "orbits"]}})
    assert cfg.art.generators == ("contours", "flowfield", "attractor", "ridgelines")
    # One stray name must not invalidate the whole config (location, schedule...).
    cfg = config.parse({"art": {"generators": ["flowfield", "mandelbrot"]},
                        "boards": {"daily": {"latitude": 1.0}}})
    assert cfg.art.generators == ("flowfield",) and cfg.boards["daily"]["latitude"] == 1.0
    # Duplicates after mapping collapse.
    assert config.parse({"art": {"generators": ["orbits", "ridgelines"]}}).art.generators == ("ridgelines",)
