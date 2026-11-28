"""Intaglio (the design system): figure plates for art and photos, shared CSS, fallbacks."""

import numpy as np
import pytest
from PIL import Image

from kindaframe import art, config, figure, intaglio
from kindaframe.imaging import grey16
from kindaframe.render import Renderer

from .conftest import H, W


def test_image_box_matches_the_design_system():
    assert figure.image_box(W, H) == (940, 1202)  # FigurePlate README: portrait on a PW4
    assert figure.image_box(H, W) == (1316, 826)  # landscape


def test_css_inlines_every_font_and_needs_no_network():
    css = intaglio.css()
    assert css.count("@font-face") == len(intaglio.FACES)
    assert "url(data:font/woff2;base64," in css and 'url("fonts/' not in css
    assert ".ig-plate" in css and "--ink" in css


def test_figure_page_places_the_image_unscaled_with_caption_tag_and_seal():
    iw, ih = figure.image_box(W, H)
    img = Image.new("L", (iw, ih), 255)
    page = figure.page(img, W, H, "de Jong attractor", "a = 1", "Pl. 332 · attractor · seed 2")
    assert f'width="{iw}" height="{ih}"' in page and "image-rendering: pixelated" in page
    assert "de Jong attractor" in page and "Pl. 332 · attractor · seed 2" in page and 'class="ig-seal"' in page
    with pytest.raises(ValueError):
        figure.page(Image.new("L", (iw - 1, ih), 255), W, H, "t", "p", "tag")  # would be scaled


def test_figure_page_escapes_text():
    iw, ih = figure.image_box(W, H)
    page = figure.page(Image.new("L", (iw, ih), 255), W, H, "<b>x</b>", "p", "t")
    assert "<b>x</b>" not in page and "&lt;b&gt;" in page


def test_dithered_art_uses_only_the_16_levels():
    iw, ih = figure.image_box(W, H)
    piece = art.GENERATORS["contours"](np.random.default_rng(1), iw, ih)
    img = art.dithered(piece, iw, ih)
    assert img.size == (iw, ih) and grey16.levels_used(img) <= set(grey16.LEVELS)


class Boom:
    def render(self, html, w, h):
        raise RuntimeError("no browser")


def test_art_falls_back_to_the_pillow_layout_without_a_browser(tmp_path):
    r = Renderer(config.parse({}, state_dir=tmp_path))
    r._html = Boom()
    f = r.render(W, H, generator="ridgelines", seed=3)
    assert f.mode == "art" and f.png[:4] == b"\x89PNG"


def test_art_goes_through_the_plate_when_the_browser_works(tmp_path):
    seen = {}

    class Fake:
        def render(self, html, w, h):
            seen["html"], seen["size"] = html, (w, h)
            return Image.new("L", (w, h), 255)

    r = Renderer(config.parse({"timezone": "Asia/Ho_Chi_Minh"}, state_dir=tmp_path))
    r._html = Fake()
    r.render(W, H, generator="ridgelines", seed=3)
    assert seen["size"] == (W, H) and "ridgelines · seed 3" in seen["html"] and "Pl. " in seen["html"]


def test_photo_plate_never_shows_the_file_name(tmp_path, photo_dir):
    seen = {}

    class Fake:
        def render(self, html, w, h):
            seen["html"] = html
            return Image.new("L", (w, h), 255)

    r = Renderer(config.parse({"mode": "photo", "photo": {"dir": str(photo_dir), "order": "sequential"}}, state_dir=tmp_path))
    r._html = Fake()
    f = r.render(W, H)
    assert f.source.startswith("photo 1/") and "Photograph" in seen["html"] and f"· {f.source}" in seen["html"]
    assert "a_portrait" not in seen["html"] and "b_landscape" not in seen["html"]
