"""Shared fixtures. Every test binds the engine to a temporary tree, never to a real one.

The marker `browser` means "needs a real Chromium". It is skipped when none is installed, so
`pytest -m "not browser"` is the fast, offline gate the brief names.
"""
from __future__ import annotations

import os
import sys
from pathlib import Path

import pytest

SRC = Path(__file__).resolve().parent.parent / "src"
if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))

from moodle_hermes import config as cfg_mod          # noqa: E402
from moodle_hermes.engine import filing, pull       # noqa: E402
from moodle_hermes.paths import UniPaths            # noqa: E402


def pytest_configure(config):
    config.addinivalue_line(
        "markers", "browser: needs a real Chromium (skipped when none is available)")


def chromium_launchopts() -> dict:
    """How every test launches Chromium: honour an explicit executable, else Playwright's default.

    A distro image or a pinned Chrome-for-Testing under `tools/` has no matching Playwright
    download, so a bare `launch()` fails - and a probe that treats that failure as "no browser"
    SKIPS the suite silently. The old marker hid `tests/test_sync.py` entirely that way.
    """
    executable = os.environ.get("PLAYWRIGHT_CHROMIUM_EXECUTABLE") or ""
    opts = {"headless": True, "args": ["--disable-gpu"]}
    if executable:
        opts["executable_path"] = executable
    return opts


def _chromium_available() -> bool:
    try:
        from playwright.sync_api import sync_playwright
    except ImportError:
        return False
    try:
        with sync_playwright() as p:
            browser = p.chromium.launch(**chromium_launchopts())
            browser.close()
        return True
    except Exception:
        return False


@pytest.hookimpl(trylast=True)
def pytest_collection_modifyitems(config, items):
    browser_items = [item for item in items if "browser" in item.keywords]
    if not browser_items:
        return
    if _chromium_available():
        return
    skip = pytest.mark.skip(reason="no Chromium available (pip install playwright + install chromium)")
    for item in browser_items:
        item.add_marker(skip)


@pytest.fixture
def uni(tmp_path: Path) -> Path:
    """A throwaway uni tree with the shape the engine expects."""
    root = tmp_path / "uni"
    (root / "classes").mkdir(parents=True)
    (root / "_INBOX").mkdir()
    (root / ".hermes").mkdir()
    return root


@pytest.fixture
def cfg() -> dict:
    return cfg_mod.defaults()


@pytest.fixture(scope="module")
def module_cfg():
    """A config bound for a module-scoped browser test: one binding, one page, several asserts."""
    defaults = cfg_mod.defaults()
    pull.reset_cancel()
    return pull.configure(cfg=defaults)


@pytest.fixture
def bound(uni: Path, cfg: dict):
    """The engine and the filer, both bound to the same throwaway tree."""
    profile = uni.parent / "browser-profile"
    info = pull.configure(cfg=cfg, uni_root=uni, profile=profile)
    filing.configure(cfg=cfg, uni_root=uni, today="2026-11-27")
    return {"uni": uni, "paths": UniPaths(uni), "info": info, "cfg": cfg, "profile": profile}


@pytest.fixture(autouse=True)
def _no_bytecode(monkeypatch):
    """A stale .pyc once executed week-old code while every check looked green."""
    monkeypatch.setattr(sys, "dont_write_bytecode", True)
    monkeypatch.delenv("MOODLE_UNI", raising=False)
