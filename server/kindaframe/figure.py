"""Intaglio FigurePlate for art and photo frames (design system: FigurePlate).

The image is dithered to the 16 levels at exactly the plate's image box and placed 1:1 in the HTML
plate; the browser adds the plate mark, caption, tag and seal in the system's fonts. Boards share
the same renderer, so every frame uses one type system.
"""

from __future__ import annotations

import base64

from markupsafe import Markup
from PIL import Image

from . import intaglio
from .boards import _ENV
from .imaging import grey16

# From the canvas edge to the image box: plate inset (plate-4) + mark (stroke-fine) + padding (plate-4),
# on both sides. Below the image: the figure gap (plate-3) + the caption (hairline, plate-2, two lines).
INSET = 2 * (32 + 2 + 32)
CAPTION = 24 + 90


def image_box(w: int, h: int) -> tuple[int, int]:
    """(width, height) to render art or a photo at for a w x h canvas: 940x1202 / 1316x826 on a PW4."""
    return w - INSET, h - INSET - CAPTION


def page(image: Image.Image, w: int, h: int, title: str, params: str, tag: str) -> str:
    if image.size != image_box(w, h):
        raise ValueError(f"image is {image.size}, the plate's box is {image_box(w, h)}")
    return _ENV.get_template("_shared/intaglio/figure.html").render(
        intaglio_css=Markup(intaglio.css()),
        image_b64=base64.b64encode(grey16.to_png(image)).decode(),
        iw=image.width, ih=image.height, w=w, h=h, landscape=w > h,
        title=title, params=params, tag=tag,
    )
