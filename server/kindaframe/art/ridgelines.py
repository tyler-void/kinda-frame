"""Ridgelines: a landscape of stacked waveforms, nearer lines hiding the ones behind.

Each line is a baseline plus a signal: a few Gaussian peaks that are strongest near the middle
of the sheet, modulated by fine noise, so the stack reads as a mountain range or a pulsar's
pulse profile. Lines are drawn from the back to the front; each one first paints white paper
under itself (hidden-line removal by the painter's algorithm), then its own stroke. Drawn at 2x
and downsampled for clean antialiased strokes.
"""

from __future__ import annotations

import numpy as np
from PIL import Image, ImageDraw

from .base import Piece


def _profile(rng: np.random.Generator, x: np.ndarray, peaks: list[tuple[float, float, float]]) -> np.ndarray:
    y = np.zeros_like(x)
    for centre, width, amp in peaks:
        y += amp * np.exp(-((x - centre) / width) ** 2)
    envelope = np.exp(-((x - 0.5) / 0.28) ** 2)  # calm at the edges, active in the middle
    noise = np.convolve(rng.normal(0, 1, x.size), np.ones(9) / 9, mode="same")
    return envelope * (y + 0.06 * noise)


def render(rng: np.random.Generator, w: int, h: int) -> Piece:
    s = 2  # supersample
    W, H = w * s, h * s
    n = int(rng.integers(44, 64))
    margin_x, top, bottom = 0.08 * W, 0.18 * H, 0.95 * H
    gap = (bottom - top) / (n - 1)
    amp = gap * float(rng.uniform(6.0, 10.0))
    x = np.linspace(0, 1, 360)
    mountains = rng.uniform(0.28, 0.72, int(rng.integers(2, 4)))  # where the range rises
    phase = rng.uniform(0, 2 * np.pi)

    img = Image.new("L", (W, H), 255)
    d = ImageDraw.Draw(img)
    stroke = max(2, int(round(1.4 * s)))
    for i in range(n):
        # each line: its own scatter of peaks around the mountains; the whole range swells and fades
        k = int(rng.integers(4, 8))
        centres = rng.choice(mountains, k) + rng.normal(0, 0.055, k)
        peaks = [(float(c), float(rng.uniform(0.012, 0.045)), float(rng.uniform(0.15, 1.0))) for c in centres]
        swell = 0.55 + 0.45 * np.sin(phase + i / n * np.pi * 1.6) ** 2
        y = swell * _profile(rng, x, peaks)
        base_y = top + i * gap
        px = margin_x + x * (W - 2 * margin_x)
        py = base_y - amp * y
        pts = list(zip(px.tolist(), py.tolist()))
        d.polygon(pts + [(px[-1], H), (px[0], H)], fill=255)  # hide everything behind this ridge
        d.line(pts, fill=0, width=stroke, joint="curve")
    small = img.resize((w, h), Image.Resampling.LANCZOS)
    paper = np.asarray(small, dtype=np.float64) / 255.0
    return Piece(paper, "Ridgelines", f"{n} lines · {len(mountains)} ranges")
