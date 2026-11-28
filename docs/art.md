# Art mode: generative pieces for the sleep screen

![The four generators, two seeds each](img/art-generators.png)

`mode = "art"` makes the server render a **new piece for every sleep**. The pieces are computed from maths and physics rather than drawn, and laid out like a print: an Intaglio figure plate (the design system's FigurePlate) with the art, a caption with the title and the parameters, the tag `Pl. <day of year> · generator · seed` and the seal.

## Where the idea comes from

The inspiration is [Blackbody](https://alistair-roberts.co.uk/blackbody) by Alistair Roberts: OLED wallpapers rendered in code from real data and simulations (Kármán vortex streets, convection, orbits, whale song). Blackbody is made for **OLED**: pure-black backgrounds and less than 3 % of pixels lit, because dark OLED pixels draw no power.

E-ink is the opposite medium. White paper is the natural background, and the panel draws power only when it changes, not for what it shows. So these pieces are **dark linework on white**.

**No Blackbody code or images are used.** Blackbody is CC BY-NC-ND 4.0, which forbids sharing adapted versions. Everything here is original code in `server/kindaframe/art/`.

## The generators

All four are pure functions `render(rng, w, h) -> Piece` (`server/kindaframe/art/*.py`). Each seed draws its parameters from `numpy.random.default_rng(seed)`, so **the same seed always gives the same image**. Render times are measured at 1072×1448 on the dev laptop; the i3 server takes about 2× as long. The server pre-renders the next frame in the background, so the Kindle normally gets an answer in about 30 ms.

| Generator | Draws | Typical render |
|---|---|---|
| `contours` | A topographic map of an imaginary landscape | 0.2–0.4 s |
| `flowfield` | Ink carried by a swirling flow | 0.4 s |
| `attractor` | The shape of a chaotic map | 0.5 s |
| `ridgelines` | Stacked waveforms over a mountain range | 0.1 s |

### `contours`: a topographic map

Height is fractal value noise: three octaves of smooth random fields, each twice as fine and half as strong as the last, domain-warped (sampled at bilinearly displaced coordinates) so ridges meander like eroded terrain. Isolines are drawn where the height crosses an equally spaced level:

```
v = h · levels,   distance to the nearest line ≈ |v − round(v)| / |∇v|
```

- **Parameters:** 14–23 levels, warp strength 0.12–0.30.
- **Rendering:** dividing by the gradient gives lines of constant pixel width on gentle and steep slopes alike. Every fifth line is an **index contour**, drawn bolder, as on survey maps. Lowlands get a faint stipple so the relief reads at a glance, and a thin neatline frames the sheet.
- **Why only three octaves:** at e-ink resolution the finer octaves only add small blobs; large landforms read as a map, not as noise. Flat summits that sit exactly on a level are skipped, so they don't leave dots.

### `flowfield`: particles in a curl-noise flow

A stream function made of a few random plane waves:

```
ψ(x, y) = Σ_k a_k·sin(k_k·(x, y) + φ_k)         velocity v = (∂ψ/∂y, −∂ψ/∂x)
```

- **Why it looks like ink in water:** the velocity is divergence-free, so streamlines never pile up into sinks. The result looks like marbled paper.
- **Parameters:** 3–6 waves (wave number 1.5–5, random direction and phase).
- **Rendering:** 5000 particles are advected for 320 Euler steps at **unit speed**, so line density stays even wherever the field is weak. Every position is accumulated into a density image, then log tone-mapped.

### `attractor`: strange attractors

Two classic 2-D chaotic maps:

```
Clifford:  x' = sin(a·y) + c·cos(a·x)      y' = sin(b·x) + d·cos(b·y)
de Jong:   x' = sin(a·y) − cos(b·x)        y' = sin(c·x) − cos(d·y)
```

- **Parameters:** `(a, b, c, d)` from a curated list (6 Clifford, 5 de Jong), each jittered by σ = 0.04.
- **Rendering:** 24 000 walkers iterate in parallel for 220 steps. The first 20 steps are discarded as the transient, leaving about 4.8 M points. The point cloud is turned so its long axis runs down the portrait screen.
- **Quality check:** a draw that collapses to a few points or floods the frame (ink coverage outside 4–75 %) is rejected and redrawn, up to 6 times.

### `ridgelines`: stacked waveforms

A stack of 44–63 horizontal lines, each a baseline plus a signal: 4–7 Gaussian peaks scattered around a few shared "mountain" positions, with a little smoothed noise, all calm at the edges and active in the middle. The amplitude swells and fades down the stack, so the range has a shape rather than repeating.

- **Hidden lines:** lines are drawn from the back (top) to the front (bottom). Each one first paints white paper under itself, then its own stroke, so nearer ridges hide the ones behind (the painter's algorithm).
- **Rendering:** drawn at 2× and downsampled for clean antialiased strokes, then dithered like the other pieces.

### Retired: `chladni` and `orbits`

The first versions shipped Chladni figures and harmonograph/epicycle orbits. They were replaced by `contours` and `ridgelines` (stronger, more illustrative on the panel). Configs that still name them keep working: `chladni` maps to `contours` and `orbits` to `ridgelines`.

## Portrait and landscape

With *Frame orientation* set to landscape in the plugin, the server renders on a 1448×1072 canvas and turns it into the buffer (`imaging/orient.py`). The plate's image box is 940×1202 in portrait and 1316×826 in landscape (`figure.image_box`). `attractor` and `orbits` turn their point cloud so its long axis runs along the frame's long side (`align` in `art/base.py`).

## Shared pipeline (`art/base.py`)

1. **Accumulate:** point clouds become per-pixel counts with `np.bincount`, about 10× faster than `np.add.at`.
2. **Tone-map:** `paper = 1 − 0.97·(log1p(d) / max)^γ`, with γ between 0.42 and 0.5. Empty pixels stay pure white.
3. **Dither:** the art is dithered (Floyd–Steinberg) to the 16 device greys at exactly the image box size (`art.dithered`).
4. **Plate:** the dithered image goes 1:1 into the HTML figure plate (`figure.py`, `boards/_shared/intaglio/figure.html`); the shared Chromium adds the plate mark, caption, tag and seal in Literata and IBM Plex Mono, and the result is quantized *without* dithering, so the text stays crisp and the art's pixels pass through unchanged. Every pixel ends up in `{0, 17, …, 255}`; the tests check this. If the browser fails, the older Pillow layout (`art.compose`) makes the frame instead.

## Using it

- **Settings** (`server/config.toml`):
  ```toml
  mode = "art"
  [art]
  generators = ["contours", "flowfield", "attractor", "ridgelines"]   # any subset
  order = "random"   # never the same generator twice in a row; or "cycle"
  ```
- **Re-render a piece you liked:** use the seed from its caption, e.g. `http://<server>:8787/frame.png?w=1072&h=1448&art=contours&seed=5`. A request with `art` or `seed` bypasses the pre-render cache.
- **Add a generator:**
  1. Add `art/<name>.py` with `render(rng, w, h) -> Piece`.
  2. Register it in `art/__init__.py` and `config.ALL_GENERATORS`.
  3. The parametrised tests in `server/tests/test_art.py` then check it automatically: size, ink coverage between 1 % and 90 %, determinism per seed, and speed.
