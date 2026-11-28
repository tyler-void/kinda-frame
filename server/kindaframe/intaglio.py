"""Intaglio, the kinda-frame design system, for HTML boards.

The files in boards/_shared/intaglio/ come from the design system unchanged: tokens.css (without
its @font-face lines), bundle.css, the fonts (Literata, IBM Plex Mono; OFL, see licenses/) and the
weather icons (icons.html, generated from its WeatherIcons component).

The renderer aborts every request that isn't a data: URI, so the fonts are inlined here.
"""

from __future__ import annotations

import base64
from functools import lru_cache
from pathlib import Path

DIR = Path(__file__).parent / "boards" / "_shared" / "intaglio"

# (family, file, weight, style): the same faces tokens.css declares.
FACES = (
    ("Literata", "Literata-Variable.woff2", "200 900", "normal"),
    ("Literata", "Literata-Italic-Variable.woff2", "200 900", "italic"),
    ("IBM Plex Mono", "IBMPlexMono-Regular.woff2", "400", "normal"),
    ("IBM Plex Mono", "IBMPlexMono-Italic.woff2", "400", "italic"),
    ("IBM Plex Mono", "IBMPlexMono-Medium.woff2", "500", "normal"),
    ("IBM Plex Mono", "IBMPlexMono-SemiBold.woff2", "600", "normal"),
)


@lru_cache(maxsize=1)
def css() -> str:
    """@font-face (inlined) + tokens.css + bundle.css, in that order."""
    faces = []
    for family, file, weight, style in FACES:
        data = base64.b64encode((DIR / "fonts" / file).read_bytes()).decode()
        faces.append(f'@font-face {{ font-family: "{family}"; src: url(data:font/woff2;base64,{data}) format("woff2"); '
                     f"font-weight: {weight}; font-style: {style}; font-display: block; }}")
    return "\n".join([*faces, (DIR / "tokens.css").read_text(), (DIR / "bundle.css").read_text()])
