"""Windows 11 DWM & native frameless window helpers (no-op off Windows)."""
from __future__ import annotations

import os
from typing import Any

HT_CAPTION = 2
HT_EDGE_MAP = {
    "w": 10, "e": 11, "n": 12, "nw": 13,
    "ne": 14, "s": 15, "sw": 16, "se": 17,
}


def hwnd_of(window: Any) -> int | None:
    native = getattr(window, "native", None)
    handle = getattr(native, "Handle", None)
    if handle is None:
        return None
    try:
        return int(handle.ToInt64())
    except Exception:
        return None


def is_maximized(window: Any) -> bool | None:
    """Query real Win32 maximized state via IsZoomed (pywebview's flag does not update)."""
    if os.name != "nt":
        return None
    hwnd = hwnd_of(window)
    if hwnd is None:
        return None
    try:
        import ctypes
        return bool(ctypes.windll.user32.IsZoomed(hwnd))
    except Exception:
        return None


def nc_action(window: Any, ht: int) -> None:
    """Hand titlebar drag (HTCAPTION=2) or edge resize to Win32 DWM on the WinForms UI thread."""
    native = getattr(window, "native", None)
    hwnd = hwnd_of(window)
    if native is None or hwnd is None:
        return
    try:
        import ctypes
        from ctypes import wintypes
        user32 = ctypes.windll.user32

        def _run() -> None:
            try:
                pt = wintypes.POINT()
                user32.GetCursorPos(ctypes.byref(pt))
                lparam = ((pt.y & 0xFFFF) << 16) | (pt.x & 0xFFFF)
                user32.ReleaseCapture()
                user32.SendMessageW(hwnd, 0x00A1, ht, lparam)
            except Exception:
                pass

        begin_invoke = getattr(native, "BeginInvoke", None)
        if callable(begin_invoke):
            from System import Action  # type: ignore[import-not-found]
            begin_invoke(Action(_run))
        else:
            _run()
    except Exception:
        pass


def start_resize(window: Any, edge: str) -> None:
    ht = HT_EDGE_MAP.get(edge)
    if ht:
        nc_action(window, ht)
