# Moodle Hermes — Brand Assets

The official app mark is a freeform **emerald M-folder** holding stacked document sheets, designed for native Windows 11 taskbar, Start Menu, Desktop, and HiDPI titlebar clarity on both light (`#F3F3F3`) and dark (`#202020`) surfaces.

```text
logo-master.png   1024 x 1024 transparent RGBA master
logo.svg          Lightweight scalable vector mark for docs and web badges
png/              logo-{16,20,24,32,40,48,64,128,256,512,1024}.png
icon.ico          Multi-resolution Windows icon (9 frames: 16, 20, 24, 32, 40, 48, 64, 128, 256)
```

## Guidelines

- **Transparent background:** All four corners have alpha `0` with zeroed RGB under transparent pixels so dark-mode compositors never show white fringes.
- **UI topbar copy:** `src/moodle_hermes/app/ui/icons/logo-64.png` must remain byte-identical to `assets/brand/png/logo-64.png` (verified by `tests/test_ui_csp.py`).
- **Windows executable & shortcuts:** PyInstaller embeds `assets/brand/icon.ico` into `MoodleHermes.exe`, and `scripts/install.ps1` copies it alongside the executable for Start Menu and Desktop shortcuts.

## Verifying or Regenerating Exports

```powershell
python scripts/make_icons.py --check   # verify all PNGs, ui copy, and 9 ICO frames
python scripts/make_icons.py           # regenerate png/, icon.ico, and ui/icons/logo-64.png from logo-master.png
```
