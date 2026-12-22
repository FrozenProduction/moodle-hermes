#!/usr/bin/env python3
"""Verify or rebuild brand PNGs, Windows icon.ico, and UI topbar logo from `assets/brand/logo-master.png`.

    python scripts/make_icons.py --check    # verifies every export, writes nothing
    python scripts/make_icons.py            # rebuilds png/, icon.ico, and ui/icons/logo-64.png

Pillow is dev/build-time only and is intentionally excluded from runtime dependencies.
"""
from __future__ import annotations

import argparse
import shutil
import struct
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
MASTER = ROOT / "assets" / "brand" / "logo-master.png"
PNG_DIR = ROOT / "assets" / "brand" / "png"
ICO = ROOT / "assets" / "brand" / "icon.ico"
UI_LOGO = ROOT / "src" / "moodle_hermes" / "app" / "ui" / "icons" / "logo-64.png"

PNG_SIZES = (16, 20, 24, 32, 40, 48, 64, 128, 256, 512, 1024)
ICO_SIZES = (16, 20, 24, 32, 40, 48, 64, 128, 256)


def _normalise(image):
    from PIL import Image

    clean = Image.new("RGBA", image.size, (0, 0, 0, 0))
    clean.paste(image, (0, 0), image)
    return clean


def _sharpen_small(image):
    """Apply subtle RGB-only unsharp mask to small icons (<=48px) while preserving smooth alpha."""
    from PIL import Image, ImageFilter

    r, g, b, a = image.split()
    rgb = Image.merge("RGB", (r, g, b)).filter(
        ImageFilter.UnsharpMask(radius=0.6, percent=90, threshold=2)
    )
    sr, sg, sb = rgb.split()
    return _normalise(Image.merge("RGBA", (sr, sg, sb, a)))


def _ico_frames(path: Path) -> list[int]:
    """Read embedded ICO frame widths directly from the binary ICO header (no Pillow needed)."""
    data = path.read_bytes()
    if len(data) < 6:
        return []
    _res, typ, count = struct.unpack_from("<HHH", data, 0)
    if typ != 1:
        return []
    widths: list[int] = []
    for i in range(count):
        w, _h, *_rest = struct.unpack_from("<BBBBHHII", data, 6 + i * 16)
        widths.append(w or 256)
    return sorted(set(widths))


def build(verbose: bool = True) -> list[str]:
    from PIL import Image

    PNG_DIR.mkdir(parents=True, exist_ok=True)
    master = _normalise(Image.open(MASTER).convert("RGBA"))
    written: list[str] = []

    for size in PNG_SIZES:
        if master.size == (size, size):
            resized = master
        else:
            resized = _normalise(master.resize((size, size), Image.Resampling.LANCZOS))
            if size <= 48:
                resized = _sharpen_small(resized)
        path = PNG_DIR / f"logo-{size}.png"
        resized.save(path, "PNG", optimize=True)
        written.append(str(path.relative_to(ROOT)))
        if verbose:
            print(f"  {path.relative_to(ROOT)}  {size}x{size}")

    frames = [Image.open(PNG_DIR / f"logo-{s}.png").convert("RGBA") for s in ICO_SIZES]
    frames[-1].save(ICO, format="ICO", sizes=[(s, s) for s in ICO_SIZES], append_images=frames[:-1])
    written.append(str(ICO.relative_to(ROOT)))
    if verbose:
        print(f"  {ICO.relative_to(ROOT)}  frames {', '.join(str(s) for s in ICO_SIZES)}")

    shutil.copy2(PNG_DIR / "logo-64.png", UI_LOGO)
    written.append(str(UI_LOGO.relative_to(ROOT)))
    if verbose:
        print(f"  {UI_LOGO.relative_to(ROOT)}  synced from logo-64.png")
    return written


def check() -> int:
    """Validate every brand PNG, the bundled UI logo, and all 9 Windows ICO frames."""
    failures = 0
    print(f"master  {MASTER.relative_to(ROOT)}  {MASTER.stat().st_size} bytes")

    for size in PNG_SIZES:
        path = PNG_DIR / f"logo-{size}.png"
        if not path.is_file():
            print(f"  {path.name:18} MISSING")
            failures += 1
            continue
        data = path.read_bytes()
        ok = data[:8] == b"\x89PNG\r\n\x1a\n"
        if ok:
            w, h = struct.unpack(">II", data[16:24])
            ok = (w == size and h == size)
        failures += 0 if ok else 1
        print(f"  {path.name:18} {size:4}x{size:<4} {len(data):7} B  {'ok' if ok else 'FAIL'}")

    if not UI_LOGO.is_file() or UI_LOGO.read_bytes() != (PNG_DIR / "logo-64.png").read_bytes():
        print(f"  {UI_LOGO.relative_to(ROOT)}  DRIFTED OR MISSING")
        failures += 1
    else:
        print(f"  {UI_LOGO.relative_to(ROOT)}  matches logo-64.png  ok")

    if not ICO.is_file():
        print(f"  {ICO.name:18} MISSING")
        failures += 1
    else:
        present = _ico_frames(ICO)
        want = list(ICO_SIZES)
        ok = present == want
        failures += 0 if ok else 1
        print(f"  {ICO.name:18} frames {present}  {'ok' if ok else 'FAIL expected ' + str(want)}")
    return failures


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Rebuild or verify Moodle Hermes brand icons.")
    ap.add_argument("--check", action="store_true", help="Verify exports without writing")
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
