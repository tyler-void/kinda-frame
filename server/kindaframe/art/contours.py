"""Contours: a topographic map of an imaginary landscape.

Height is fractal value noise (several octaves of smooth random fields, each twice as fine and
half as strong as the last), optionally domain-warped so ridges meander like eroded terrain.
Isolines are drawn where the height crosses an equally spaced level:

    v = h · levels,   distance to the nearest line ≈ |v − round(v)| / |∇v|

which gives lines of constant pixel width regardless of slope. Every fifth line is an index
contour, drawn bolder, as on survey maps; lowlands get a faint stipple so the relief reads at a
glance on a 16-grey panel.
"""

from __future__ import annotations

import numpy as np
from PIL import Image

from .base import Piece


def _smooth_noise(rng: np.random.Generator, w: int, h: int, cells: int) -> np.ndarray:
    """A random field on a coarse grid, upsampled with bicubic interpolation: smooth hills."""
    gw = max(2, cells)
    gh = max(2, int(round(cells * h / w)))
    grid = rng.random((gh + 3, gw + 3)).astype(np.float32)
    img = Image.fromarray(grid, mode="F").resize((w + 2 * w // gw, h + 2 * h // gh), Image.Resampling.BICUBIC)
    a = np.asarray(img, dtype=np.float64)
    oy, ox = h // gh, w // gw
    return a[oy:oy + h, ox:ox + w]


def _bilinear(a: np.ndarray, x: np.ndarray, y: np.ndarray) -> np.ndarray:
    """Sample `a` at fractional coordinates (smooth warps: whole-pixel sampling folds lines)."""
    x0, y0 = np.floor(x).astype(np.int64), np.floor(y).astype(np.int64)
    fx, fy = x - x0, y - y0
    return (a[y0, x0] * (1 - fx) * (1 - fy) + a[y0, x0 + 1] * fx * (1 - fy)
            + a[y0 + 1, x0] * (1 - fx) * fy + a[y0 + 1, x0 + 1] * fx * fy)


def _fbm(rng: np.random.Generator, w: int, h: int, base: int, octaves: int = 3) -> np.ndarray:
    out = np.zeros((h, w))
    amp, total = 1.0, 0.0
    for o in range(octaves):
        out += amp * _smooth_noise(rng, w, h, base * 2 ** o)
        total += amp
        amp *= 0.5
    out /= total
    return (out - out.min()) / (np.ptp(out) or 1.0)


def render(rng: np.random.Generator, w: int, h: int) -> Piece:
    base = 2  # large landforms; fine octaves only add clutter at e-ink resolution
    levels = int(rng.integers(14, 24))
    warp = float(rng.uniform(0.12, 0.3))
    height = _fbm(rng, w, h, base)
    if warp > 0.02:  # domain warp: sample the field at displaced coordinates -> meandering ridges
        dx = (_fbm(rng, w, h, base, 2) - 0.5) * warp * w
        dy = (_fbm(rng, w, h, base, 2) - 0.5) * warp * h
        yy, xx = np.mgrid[0:h, 0:w].astype(np.float64)
        height = _bilinear(height, np.clip(xx + dx, 0, w - 1.001), np.clip(yy + dy, 0, h - 1.001))
    height = height ** 1.15  # flatter valleys, steeper peaks

    v = height * levels
    gy, gx = np.gradient(v)
    grad = np.hypot(gx, gy) + 1e-6
    nearest = np.round(v)
    dist = np.abs(v - nearest) / grad  # distance to the nearest isoline, in pixels
    index = (nearest.astype(np.int64) % 5) == 0
    width = np.where(index, 1.6, 0.7)
    line = np.clip(1.0 - dist / width, 0.0, 1.0)
    line[grad < 0.004] = 0.0  # flat summits/saddles exactly on a level would otherwise blot
    line = np.where(index, line, line * 0.85)

    lowland = np.clip(0.35 - height, 0.0, 0.35) / 0.35  # faint stipple in the valleys
    paper = 1.0 - 0.95 * line - 0.10 * lowland * (1.0 - line)
    paper[:2, :] = paper[-2:, :] = 0.2  # neatline, as on a map sheet
    paper[:, :2] = paper[:, -2:] = 0.2
    return Piece(np.clip(paper, 0.0, 1.0), "Contours",
                 f"{levels} levels · index every 5 · warp {warp:.2f}")
