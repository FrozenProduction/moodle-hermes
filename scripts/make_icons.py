#!/usr/bin/env python3
"""Rebuild every brand export from `assets/brand/logo.svg`. One master, one silhouette, all sizes.

    py -3 -m venv /tmp/iconvenv && /tmp/iconvenv/bin/pip install cairosvg pillow
    /tmp/iconvenv/bin/python scripts/make_icons.py            # writes assets/brand/
    /tmp/iconvenv/bin/python scripts/make_icons.py --check    # verifies, writes nothing

WHY THIS SCRIPT EXISTS
    The icon is a single filled path with two even-odd cutouts. Its silhouette at 16 px must be the
    same silhouette as at 1024 px, so **every** size is rasterised directly from the vector — never
    by shrinking a large PNG through a chain of sizes, and never by hand-drawing small pixel art.
    A hand-typed 16 px grid was the one thing that made the earlier cuts look like a different mark.

    It is a dev tool, not a runtime dependency: cairosvg and Pillow are needed here and nowhere
    else, so they stay out of pyproject.toml on purpose.

OUTPUT
    assets/brand/logo.svg                 (input; the master)
    assets/brand/png/logo-<size>.png      16 20 24 32 40 48 64 128 256 512 1024
    assets/brand/icon.ico                 frames 16 20 24 32 40 48 64 256 (256 stored as PNG)
"""
from __future__ import annotations

import argparse
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
MASTER = ROOT / "assets" / "brand" / "logo.svg"
PNG_DIR = ROOT / "assets" / "brand" / "png"
ICO = ROOT / "assets" / "brand" / "icon.ico"

PNG_SIZES = (16, 20, 24, 32, 40, 48, 64, 128, 256, 512, 1024)
ICO_SIZES = (16, 20, 24, 32, 40, 48, 64, 256)

# Surfaces the brand is measured against (Windows 11 light and taskbar dark).
LIGHT = "#F3F3F3"
DARK = "#202020"
MIN_CONTRAST = 3.0


def render(size: int):
    """One PNG, rendered straight from the SVG at this exact size."""
    import cairosvg
    from PIL import Image

    raw = cairosvg.svg2png(url=str(MASTER), output_width=size, output_height=size)
    return Image.open(__import__("io").BytesIO(raw)).convert("RGBA")


def normalise(image):
    """Transparent pixels must be (0,0,0,0): a white RGB under alpha 0 shows as a fringe."""
    from PIL import Image

    clean = Image.new("RGBA", image.size, (0, 0, 0, 0))
    clean.paste(image, (0, 0), image)
    return clean


def _rgba_pixels(image) -> list[tuple[int, int, int, int]]:
    """Pixel tuples via `tobytes()`, which no Pillow version deprecates (getdata() does)."""
    raw = image.convert("RGBA").tobytes()
    return [tuple(raw[i:i + 4]) for i in range(0, len(raw), 4)]


def _grey_pixels(image) -> list[int]:
    """One byte per pixel, for an alpha or grey channel."""
    return list(image.convert("L").tobytes())


def luminance(hex_colour: str) -> float:
    value = hex_colour.lstrip("#")
    channels = [int(value[i:i + 2], 16) / 255 for i in (0, 2, 4)]

    def linear(c: float) -> float:
        return c / 12.92 if c <= 0.04045 else ((c + 0.055) / 1.055) ** 2.4

    r, g, b = (linear(c) for c in channels)
    return 0.2126 * r + 0.7152 * g + 0.0722 * b


def contrast(a: str, b: str) -> float:
    hi, lo = sorted((luminance(a), luminance(b)), reverse=True)
    return (hi + 0.05) / (lo + 0.05)


def darkest_and_lightest(image) -> tuple[str, str]:
    """The two gradient stops actually painted, read back from the render.

    A gradient means "the mark" is a range, so the contrast check has to use both ends of that
    range: the darkest ink against the dark surface, the lightest against the light one.
    """
    pixels = [px for px in _rgba_pixels(image) if px[3] == 255]
    if not pixels:
        raise SystemExit("the render is empty")
    lo = min(pixels, key=lambda px: luminance("#%02x%02x%02x" % px[:3]))
    hi = max(pixels, key=lambda px: luminance("#%02x%02x%02x" % px[:3]))
    return "#%02x%02x%02x" % lo[:3], "#%02x%02x%02x" % hi[:3]


def build(verbose: bool = True) -> list[str]:
    PNG_DIR.mkdir(parents=True, exist_ok=True)
    written: list[str] = []
    for size in PNG_SIZES:
        image = normalise(render(size))
        path = PNG_DIR / f"logo-{size}.png"
        image.save(path, "PNG", optimize=True)
        written.append(str(path.relative_to(ROOT)))
        if verbose:
            print(f"  {path.relative_to(ROOT)}  {size}x{size}")

    frames = [normalise(render(size)) for size in ICO_SIZES]
    # Pillow writes every frame from the list; 256 is stored as PNG inside the ICO by default.
    frames[-1].save(ICO, format="ICO", sizes=[(s, s) for s in ICO_SIZES],
                    append_images=frames[:-1])
    written.append(str(ICO.relative_to(ROOT)))
    if verbose:
        print(f"  {ICO.relative_to(ROOT)}  frames {', '.join(str(s) for s in ICO_SIZES)}")
    return written


def check() -> int:
    """Open every export, assert the silhouette and the contrast. Returns the failure count."""
    from PIL import Image

    failures = 0
    print(f"master  {MASTER.relative_to(ROOT)}  {MASTER.stat().st_size} bytes")

    hero = normalise(render(256))
    dark_ink, light_ink = darkest_and_lightest(hero)
    for surface, label in ((LIGHT, "light"), (DARK, "dark")):
        worst = min(contrast(dark_ink, surface), contrast(light_ink, surface))
        ok = worst >= MIN_CONTRAST
        failures += 0 if ok else 1
        print(f"  contrast {label:5} ink {light_ink}..{dark_ink} on {surface}"
              f"  worst {worst:.2f}:1  {'ok' if ok else 'FAIL'} (min {MIN_CONTRAST}:1)")

    hero_bbox = hero.getchannel("A").getbbox()
    if hero_bbox:
        cx = (hero_bbox[0] + hero_bbox[2]) / 2
        cy = (hero_bbox[1] + hero_bbox[3]) / 2
        off = max(abs(cx - 128), abs(cy - 128))
        ok = off <= 0.5
        failures += 0 if ok else 1
        print(f"  optical centre  ({cx:.1f}, {cy:.1f}) vs (128, 128) offset {off:.1f} px"
              f"  {'ok' if ok else 'FAIL'}")

    for size in PNG_SIZES:
        path = PNG_DIR / f"logo-{size}.png"
        if not path.exists():
            print(f"  {path.name:18} MISSING")
            failures += 1
            continue
        with Image.open(path) as image:
            image.verify()
        image = Image.open(path).convert("RGBA")
        corners = [image.getpixel(xy) for xy in
                   ((0, 0), (size - 1, 0), (0, size - 1), (size - 1, size - 1))]
        worst_alpha = max(px[3] for px in corners)
        # Coverage: the mark must actually be painted, and must not be a full square tile.
        alpha = image.getchannel("A")
        painted = sum(1 for v in _grey_pixels(alpha) if v > 0) / (size * size)
        ok = worst_alpha <= 10 and 0.35 <= painted <= 0.80
        failures += 0 if ok else 1
        print(f"  {path.name:18} {size:4}x{size:<4} corner alpha {worst_alpha:3}"
              f"  ink {painted * 100:4.1f}%  {'ok' if ok else 'FAIL'}")

    with Image.open(ICO) as ico:
        got = sorted(ico.info.get("sizes", set()))
        icns = ico.ico.sizes() if hasattr(ico, "ico") else set()
        present = sorted({s[0] for s in icns})
        want = list(ICO_SIZES)
        ok = present == want
        failures += 0 if ok else 1
        print(f"  icon.ico           frames {present}  {'ok' if ok else 'FAIL expected ' + str(want)}")
    return failures


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Rebuild the brand PNGs and the .ico from logo.svg.")
    ap.add_argument("--check", action="store_true", help="verify the exports, write nothing")
    args = ap.parse_args(argv)
    if not MASTER.exists():
        print(f"missing master: {MASTER}")
        return 2
    if args.check:
        return 1 if check() else 0
    written = build()
    print(f"\n{len(written)} file(s) written from {MASTER.name}")
    return 1 if check() else 0


if __name__ == "__main__":
    sys.exit(main())
