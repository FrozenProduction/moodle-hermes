# Moodle Hermes — brand

The chosen mark is **Chegada**: an inbox tray whose open mouth is an envelope, with one sheet
dropping in. It fuses the two meanings the app has — *a place where material arrives* and
*arrival/delivery* — in a single mass, and it is a fill, not a stroke, so nothing can thin out
as it shrinks.

```
logo.svg      the master. 256-unit canvas, 24-unit keyline, one path with two even-odd cutouts
png/          logo-16 20 24 32 40 48 64 128 256 512 1024 .png   (every size rendered from the SVG)
icon.ico      Windows icon: frames 16, 20, 24, 32, 40, 48, 64, 256 (256 stored as PNG in the ICO)
```

## Palette

| Role | Hex | OKLCH L\* | Contrast on `#F3F3F3` | Contrast on `#202020` |
|---|---|---|---|---|
| Brand base | `#007A48` | 50.98 | **4.88 : 1** | **3.01 : 1** |
| Gradient top | `#0B8E56` | 57.01 | 3.77 : 1 | 3.89 : 1 |

The fill is a top-lit same-hue gradient `#0B8E56 → #007A48`: a **6.0 L\* spread**, inside the
skill's ±8 limit, with no hue shift (both stops sit at OKLCH h ≈ 156.8°). Both stops clear the
**≥ 3 : 1** floor against both surfaces, so the mark needs no second polarity for either theme —
the worst pairing in the set is `#007A48` on the dark taskbar at 3.01 : 1. UI text colours are
derived separately (see `src/moodle_hermes/app/ui/app.css`), not from this table.

## Clear space

The keyline is 24 units on the 256 canvas, so the mark carries **9.375 % of its height** as
optically empty margin on every side by construction. Never crop into `png/` files: they are
square and already padded. Minimum clear space beside another element is that same 9.4 % — at a
32 px render, 3 px; at 16 px, 1.5 px is the floor, so keep small icons isolated in a tray.

## Sizes and rules

- **Every** export is rasterised directly from `logo.svg` — no step-chained downscales, no
  hand-drawn small cuts. The 16 px frame is the same silhouette as the 1024 px one; measured
  alpha correlation against a 1024 downscale is 0.98 (16 px) and 0.989 (24 px).
- Transparent exports: all four corners are alpha 0, and every pixel with alpha 0 also has RGB 0,
  so a dark-mode compositor cannot show a white fringe.
- No real text in the mark at any size — the sheet is geometry, not a glyph.
- On Windows the taskbar and title-bar icon come from the **executable**, not from pywebview:
  PyInstaller must be given `--icon assets/brand/icon.ico` (Phase 3).

## Rebuilding

```bash
py -3 -m venv /tmp/iconvenv && /tmp/iconvenv/bin/pip install cairosvg pillow
/tmp/iconvenv/bin/python scripts/make_icons.py          # writes png/ and icon.ico
/tmp/iconvenv/bin/python scripts/make_icons.py --check  # verifies, writes nothing
```

`--check` re-opens every file, asserts corner alpha ≤ 10, printed ink between 35 % and 80 % of the
canvas, the optical centre within 0.5 px of the canvas centre, both contrast ratios, and that the
ICO actually declares frames `16 20 24 32 40 48 64 256`. It exits non-zero on any failure, so a
regression in the master is caught instead of shipped.

cairosvg and Pillow are **build-time only** and deliberately absent from `pyproject.toml`.
