"""The page must be found from a source checkout AND from a PyInstaller bundle.

`install.ps1` ships whatever `build-windows.ps1` produced, so a path that only works in the
checkout is not a cosmetic bug: the installed app opens a blank window, or refuses to start,
on the one machine that matters. Both branches are asserted here; the real bundle is checked
by `scripts/build-windows.ps1` on the Windows host.
"""
from __future__ import annotations

import sys
import types
from pathlib import Path

from moodle_hermes.app import main as app_main


def test_ui_sits_next_to_the_module_in_a_checkout(monkeypatch):
    """No bundle: the page is a sibling of main.py, exactly as the repo ships it."""
    monkeypatch.delattr(sys, "_MEIPASS", raising=False)

    expected = Path(app_main.__file__).resolve().parent / "ui" / "index.html"
    assert app_main.ui_path() == expected
    assert expected.is_file(), "the checkout is missing its own page"


def test_ui_is_located_through_meipass_in_a_frozen_bundle(monkeypatch, tmp_path):
    """PyInstaller sets sys._MEIPASS; the UI data is bundled under that root."""
    bundle = tmp_path / "_internal"
    page = bundle / "moodle_hermes" / "app" / "ui" / "index.html"
    page.parent.mkdir(parents=True)
    page.write_text("<!doctype html><title>frozen</title>", encoding="utf-8")
    monkeypatch.setattr(sys, "_MEIPASS", str(bundle), raising=False)

    assert app_main.ui_path() == page
    assert page.is_file()


def test_the_url_is_a_file_url_with_forward_slashes(monkeypatch, tmp_path):
    """A Windows file:// URL with backslashes is not a URL; pywebview would serve it instead."""
    bundle = tmp_path / "bundle"
    page = bundle / "moodle_hermes" / "app" / "ui" / "index.html"
    page.parent.mkdir(parents=True)
    page.write_text("<!doctype html>", encoding="utf-8")
    monkeypatch.setattr(sys, "_MEIPASS", str(bundle), raising=False)

    url = app_main.ui_url()
    assert url.startswith("file://")
    assert "\\" not in url
    assert url.endswith("/moodle_hermes/app/ui/index.html")


def test_a_missing_page_is_reported_not_raised(monkeypatch, tmp_path, capsys):
    """The installed app must say what is missing instead of a traceback in a console-less window.

    pywebview is stubbed out here on purpose: importing the real one evaluates `base_uri()` at
    module import time, and that function raises on a `_MEIPASS` it cannot find - which would test
    pywebview, not this guard. The guard must fire before any import of the GUI toolkit.
    """
    monkeypatch.setattr(sys, "_MEIPASS", str(tmp_path / "nowhere"), raising=False)
    monkeypatch.setitem(sys.modules, "webview", types.ModuleType("webview"))

    assert app_main.ui_path().exists() is False
    assert app_main.main([]) == 2
    assert "missing" in capsys.readouterr().err.lower()

