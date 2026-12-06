"""The window: one pywebview window, one `file://` page, no server and no open port.

    python -m moodle_hermes            # CLI default: sync
    python -m moodle_hermes gui        # this window
    moodle-hermes-app                  # the GUI entry point (pyproject [project.gui-scripts])

WHY `file://` AND NOT A LOCAL SERVER
    v1 ran a loopback HTTP server on 127.0.0.1 and guarded it with a Host/Origin check. That is a
    listening socket any local process can talk to. pywebview only starts its Bottle server when a
    window URL is a bare local path; for a `file://` URL it calls `is_local_url()` -> False and lets
    WebView2 navigate the document directly. So the page is a file, the bridge is
    `window.chrome.webview.postMessage`, and nothing is exposed on the network. Verified on the real
    Windows host with scripts/probe-webview.ps1 (4/4 checks).
"""
from __future__ import annotations

import sys
from pathlib import Path

APP_TITLE = "Moodle Hermes"
MIN_SIZE = (900, 620)
DEFAULT_SIZE = (1120, 760)

# Where the page lives, both from a source checkout and from a PyInstaller --onedir bundle.
#
# PyInstaller 6.x sets sys._MEIPASS in a onedir build too (it points at `dist/MoodleHermes/_internal`),
# and its frozen import hook makes `__file__` a path under that root that does not exist on disk:
# `<_MEIPASS>/moodle_hermes/app/__init__.py`. So `Path(__file__).parent / "ui"` resolves to a real
# directory name that holds nothing, and the installed app would open a blank window. The bundle
# root is therefore consulted first, and the UI is resolved as data under `moodle_hermes/app/ui`.
UI_SUBDIR = ("moodle_hermes", "app", "ui")


def bundle_root() -> Path | None:
    """The frozen app's data root, or None in a source checkout.

    `sys._MEIPASS` is PyInstaller's; `sys.frozen` without it is another freezer's convention, where
    the executable's own directory is the root.
    """
    meipass = getattr(sys, "_MEIPASS", None)
    if meipass:
        return Path(meipass)
    if getattr(sys, "frozen", False):
        return Path(sys.executable).resolve().parent
    return None


def ui_dir() -> Path:
    """The directory holding index.html, app.css, app.js, strings.js and icons/."""
    root = bundle_root()
    if root is not None:
        return root.joinpath(*UI_SUBDIR)
    return Path(__file__).resolve().parent / "ui"


def ui_path() -> Path:
    """The page's absolute path."""
    return ui_dir() / "index.html"


def ui_url() -> str:
    """A `file://` URL pywebview will navigate directly, instead of serving it over HTTP."""
    return ui_path().resolve().as_uri()


def create_api(**kwargs):
    """Imported lazily so `import moodle_hermes.app.main` never drags in Playwright."""
    from .api import Api

    return Api(**kwargs)


def _startup_bg_color() -> str:
    """Match Windows app theme before WebView2 paints, avoiding a white flash in dark mode."""
    if sys.platform.startswith("win"):
        try:
            import winreg
            with winreg.OpenKey(
                winreg.HKEY_CURRENT_USER,
                r"Software\Microsoft\Windows\CurrentVersion\Themes\Personalize",
            ) as key:
                val, _ = winreg.QueryValueEx(key, "AppsUseLightTheme")
                if int(val) == 0:
                    return "#1B1B1B"
        except Exception:
            pass
    return "#F3F3F3"


def _apply_win11_chrome(window) -> None:
    """Request Windows 11 DWM rounded corners on the frameless window."""
    if not sys.platform.startswith("win"):
        return
    try:
        import ctypes
        native = getattr(window, "native", None)
        handle = getattr(native, "Handle", None)
        if handle is None:
            return
        hwnd = int(handle.ToInt64())
        dwmapi = ctypes.windll.dwmapi
        dwmapi.DwmSetWindowAttribute(hwnd, 33, ctypes.byref(ctypes.c_int(2)), 4)
    except Exception:
        pass


def main(argv: list[str] | None = None) -> int:
    """Open the window and block until it closes. Returns a process exit code."""
    argv = list(sys.argv[1:] if argv is None else argv)
    if not ui_path().exists():
        print(f"the UI is missing: {ui_path()}", file=sys.stderr)
        return 2
    try:
        import webview
    except ImportError:
        print("pywebview is not installed. Install it with:\n"
              "  pip install pywebview==6.2.1 pythonnet==3.2.1", file=sys.stderr)
        return 2

    api = create_api()
    window = webview.create_window(
        APP_TITLE,
        url=ui_url(),
        js_api=api,
        width=DEFAULT_SIZE[0],
        height=DEFAULT_SIZE[1],
        min_size=MIN_SIZE,
        frameless=True,
        easy_drag=False,
        shadow=True,
        text_select=False,
        confirm_close=False,
        background_color=_startup_bg_color(),
    )
    # Hand the window to the bridge: pick_folder and quit need it, and a module-level global
    # would be one more thing to keep in sync.
    api._window = window
    try:
        window.events.shown += lambda: _apply_win11_chrome(window)
    except Exception:
        pass

    # `gui=` picks the backend. On Windows "edgechromium" is WebView2; anywhere else pywebview
    # falls back to whatever it has, which is what lets the page be exercised headlessly in tests.
    kwargs: dict = {"debug": False}
    if sys.platform.startswith("win"):
        kwargs["gui"] = "edgechromium"
    try:
        webview.start(**kwargs)
    except Exception as exc:                       # no WebView2 runtime at all
        print(f"the window could not start: {exc}", file=sys.stderr)
        print("On Windows this usually means the WebView2 runtime is not installed:\n"
              "  https://developer.microsoft.com/microsoft-edge/webview2/", file=sys.stderr)
        return 3
    return 0


if __name__ == "__main__":
    sys.exit(main())
