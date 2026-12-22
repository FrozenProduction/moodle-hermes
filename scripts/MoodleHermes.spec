# -*- mode: python ; coding: utf-8 -*-
"""PyInstaller spec for Moodle Hermes: a onedir, windowed Windows app.

WHY A SPEC AND NOT A LONG COMMAND LINE
    Three facts belong in a reviewed file, not in a `--add-data` string that is easy to get subtly
    wrong: the UI is *data* (not code), Playwright's driver ships a ~150 MB `node` binary that must be
    collected whole, and **no browser may ever be bundled**. The spec is also what makes the checks in
    `build-windows.ps1` possible: it can assert on the produced tree instead of trusting flags.

WHAT IS BUNDLED, AND WHAT IS NOT
    moodle_hermes/app/ui/   index.html, app.css, app.js, strings.js, icons/*.svg, icons/LICENSE.md
    playwright/driver/      node(.exe) + package/ (cli.js, lib/, browsers.json) - the driver only
    NOT bundled             any Chromium or WebView2 browser binary. The app drives the browser the
                            user already has (Brave/Chrome/Edge) through `executable_path`, so no
                            `ms-playwright` directory is ever copied and nothing is downloaded.

    pywebview's own `hook-webview.py` (registered via its `pyinstaller40` entry point) collects
    `webview/lib/**` (the WebView2Loader DLLs) and `webview/js`; pythonnet's `hook-clr.py` from
    pyinstaller-hooks-contrib brings `Python.Runtime.dll`. Neither is listed by hand below. The
    `hiddenimports` are the modules those hooks cannot see, because pywebview selects its backend
    with `import webview.platforms.<name> as guilib` inside a function body.
"""
from __future__ import annotations

import sys
from pathlib import Path

from PyInstaller.utils.hooks import collect_data_files, collect_submodules

ROOT = Path(SPECPATH).resolve().parent       # noqa: F821 - SPECPATH is injected by PyInstaller
SRC = ROOT / "src"
UI_ROOT = SRC / "moodle_hermes" / "app" / "ui"
IS_WIN = sys.platform == "win32"

sys.path.insert(0, str(SRC))
from moodle_hermes._version import __version__ as APP_VERSION, version_tuple as _version_tuple

WIN_VERSION_INFO = None
if IS_WIN:
    from PyInstaller.utils.win32.versioninfo import (
        FixedFileInfo, StringFileInfo, StringStruct, StringTable,
        VSVersionInfo, VarFileInfo, VarStruct,
    )
    _vt = _version_tuple(APP_VERSION)
    WIN_VERSION_INFO = VSVersionInfo(
        ffi=FixedFileInfo(
            filevers=_vt,
            prodvers=_vt,
            mask=0x3F,
            flags=0x0,
            OS=0x40004,
            fileType=0x1,
            subtype=0x0,
            date=(0, 0),
        ),
        kids=[
            StringFileInfo([
                StringTable("040904B0", [
                    StringStruct("CompanyName", "FrozenProduction"),
                    StringStruct("FileDescription", "Moodle Hermes — Moodle Material Sync"),
                    StringStruct("FileVersion", APP_VERSION),
                    StringStruct("InternalName", "MoodleHermes"),
                    StringStruct("OriginalFilename", "MoodleHermes.exe"),
                    StringStruct("ProductName", "Moodle Hermes"),
                    StringStruct("ProductVersion", APP_VERSION),
                ])
            ]),
            VarFileInfo([VarStruct("Translation", [1033, 1200])]),
        ],
    )

# --- the UI, as data ------------------------------------------------------------------------
# `moodle_hermes/app/main.py` resolves the page under <bundle>/moodle_hermes/app/ui, so this
# destination is the contract with that function. tests/test_frozen_path.py pins the function side;
# build-windows.ps1 asserts the produced tree against it.
#
# In a `datas` tuple the second element is the DESTINATION DIRECTORY, never the destination file.
# Writing "<dir>/index.html" produces "<dir>/index.html/index.html" and the page then fails to load
# inside the bundle while the checkout still looks perfect. The first real build caught this.
datas: list[tuple[str, str]] = []
for path in sorted(UI_ROOT.rglob("*")):
    if path.is_file():
        relative = path.relative_to(UI_ROOT)
        datas.append((str(path), str(Path("moodle_hermes/app/ui") / relative.parent)))

# --- Playwright's driver, never its browsers ------------------------------------------------
# The driver is a subdirectory holding an executable named `node`. `collect_data_files` keeps it
# (it has no binary suffix, and it only filters .py/.pyc/.so), and `browsers.json` stays metadata:
# nothing here points at a browser we ship.
datas += collect_data_files("playwright", subdir="driver")

# --- modules imported by name at runtime ---------------------------------------------------
hiddenimports = [
    # Playwright's sync API is imported lazily by the bridge, once per run.
    "playwright.sync_api",
    "playwright._impl._driver",
    # The engine modules are reached through lazy imports in the CLI and the bridge.
    "moodle_hermes.engine.filing",
    "moodle_hermes.engine.pull",
    "moodle_hermes._version",
    "moodle_hermes.browser",
    "moodle_hermes.config",
    "moodle_hermes.logging_setup",
    "moodle_hermes.paths",
    "moodle_hermes.updates",
    "moodle_hermes.watchdog",
]
hiddenimports += collect_submodules("playwright.sync_api")

if IS_WIN:
    # The Windows backend chain, plus the .NET binding it loads by name.
    hiddenimports += [
        "webview.platforms.winforms",
        "webview.platforms.edgechromium",
        "webview.platforms.win32",
        "clr",
        "pythonnet",
    ]

# --- the entry point ------------------------------------------------------------------------
# A launcher script instead of `-m moodle_hermes`: a frozen package cannot be the entry point, and
# this keeps argv behaviour identical to the CLI (no arguments opens the window).
entry = ROOT / "scripts" / "entry_gui.py"

a = Analysis(                                       # noqa: F821
    [str(entry)],
    pathex=[str(SRC)],
    binaries=[],
    datas=datas,
    hiddenimports=hiddenimports,
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=[
        # Never ship a second GUI toolkit or a test runner inside a 300 MB bundle.
        "tkinter",
        "pytest",
        "pydoc_data",
    ],
    noarchive=False,
)
pyz = PYZ(a.pure)                                   # noqa: F821

exe = EXE(                                          # noqa: F821
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,
    name="MoodleHermes",
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=False,                                      # UPX on a .NET-hosting exe breaks WebView2 loading
    console=False,                                  # --windowed: no console window, ever
    disable_windowed_traceback=False,
    argv_emulation=False,
    target_arch=None,
    codesign_identity=None,
    entitlements_file=None,
    icon=str(ROOT / "assets" / "brand" / "icon.ico") if IS_WIN else None,
    version=WIN_VERSION_INFO,
)

coll = COLLECT(                                     # noqa: F821
    exe,
    a.binaries,
    a.datas,
    strip=False,
    upx=False,
    upx_exclude=[],
    name="MoodleHermes",
)
