# Icons

22 SVG line icons used by the window. All of them are **drawn for this project** on a shared
24-unit grid, 1.75-unit stroke, round caps and joins, `currentColor`, `aria-hidden="true"`.
They are not copied from any icon library and carry no third-party licence.

```
folder.svg  refresh.svg  check.svg  x.svg  alert.svg  wifi-off.svg
log-in.svg  log-out.svg  sliders.svg  arrow-right.svg  external.svg
file-text.svg  chevron-right.svg  chevron-down.svg  info.svg  inbox.svg
download.svg  spinner.svg  clock.svg  plus.svg  minus.svg  trash.svg
```

## Why they are files, not a sprite or a font

The page runs under `default-src 'self'`, so an inline `<svg>` is allowed but a `<use href="#…">`
sprite would need the sprite inlined into `index.html` — and one long inline blob is exactly what
the CSP audit has to read through. Separate `.svg` files are fetched from `file://` as images,
which the same policy allows (`img-src 'self'`), and each one stays reviewable on its own.

`app.js` replaces an `icon(name)` call with a masked `<span>` so a colour change is one CSS
property (`background-color: currentColor`) and never a second copy of the path.

## Licence

**Public domain / CC0-1.0.** These glyphs were produced for Moodle Hermes; there is no upstream
to attribute. They may be reused freely. The stroke geometry follows the conventions of Feather
Icons (MIT) and Lucide (ISC) — a 24-unit grid, square butt caps on straight runs — but no path
data is copied from either set, so neither licence file is required.

If an icon is ever taken from a library instead, its licence file must be added here **before**
the icon ships.
