"""The browser side: find an installed browser, own the profile, leave nothing behind.

    exe = find_executable(preferred="auto", explicit=None)
    ctx = launch(playwright, profile=..., ephemeral=False, headless=True)

Rules this module exists to keep:
  - never download Chromium; drive the Edge/Brave/Chrome the machine already has
  - the profile lives in the app's data directory, never inside uni/
  - after a run the caches are deleted, the login cookies are kept
  - session_mode="ephemeral" uses a temp directory, removed in a finally block
"""
from __future__ import annotations

import contextlib
import os
import shutil
import tempfile
from pathlib import Path

# Where a browser records the things that are pure cache. The profile keeps Cookies and Login Data.
CACHE_DIRS = (
    "Cache",
    "Code Cache",
    "GPUCache",
    "Service Worker/CacheStorage",
    "ShaderCache",
    "GrShaderCache",
    "DawnGraphiteCache",
    "DawnWebGPUCache",
)

# (name, path relative to an install root). Derived per-machine in find_executable().
#
# ORDER IS A PRODUCT DECISION, FIRST MATCH WINS. Brave and Chrome are what the user installed on
# purpose; Edge ships with Windows whether he wants it or not. On the first real smoke test the app
# reported "edge encontrado" on a machine where Brave was installed, and the profile he had been
# signing into was not the one the app drove (28/11/2026). Edge stays LAST, as a working fallback.
INSTALLED = (
    ("brave", "BraveSoftware/Brave-Browser/Application/brave.exe"),
    ("chrome", "Google/Chrome/Application/chrome.exe"),
    ("edge", "Microsoft/Edge/Application/msedge.exe"),
)

# What a person reads on screen. Never `edge` or `brave` in a sentence.
DISPLAY_NAMES = {"brave": "Brave", "chrome": "Chrome", "edge": "Edge", "custom": "Browser"}

EXE_NAMES = {"edge": "msedge.exe", "chrome": "chrome.exe", "brave": "brave.exe"}


def display_name(name: str) -> str:
    """`edge` -> `Edge`. An unknown name is capitalised rather than shown raw."""
    if not name:
        return ""
    return DISPLAY_NAMES.get(name.lower(), name[:1].upper() + name[1:])


def install_roots() -> tuple[Path, ...]:
    """Every directory a browser might be installed under, from the environment."""
    out: list[Path] = []
    for var in ("ProgramFiles", "ProgramFiles(x86)", "LOCALAPPDATA"):
        value = os.environ.get(var)
        if value:
            out.append(Path(value))
    return tuple(out)


def registry_app_paths() -> list[str]:
    """`App Paths` is where an installer records its executable. Windows only; [] elsewhere."""
    if os.name != "nt":
        return []
    try:
        import winreg
    except ImportError:
        return []
    found: list[str] = []
    for exe in EXE_NAMES.values():
        for hive in (winreg.HKEY_LOCAL_MACHINE, winreg.HKEY_CURRENT_USER):
            sub = rf"SOFTWARE\Microsoft\Windows\CurrentVersion\App Paths\{exe}"
            try:
                with winreg.OpenKey(hive, sub) as key:
                    value = winreg.QueryValue(key, None)
            except OSError:
                continue
            if value and value not in found:
                found.append(value)
    return found


def candidates(preferred: str = "auto", explicit: str | None = None) -> list[str]:
    """Installed browsers, preferred first. A named executable is never second-guessed."""
    if explicit:
        return [explicit]
    order = list(INSTALLED)
    if preferred != "auto":
        order.sort(key=lambda pair: pair[0] != preferred)
    found: list[str] = []
    for _name, rel in order:
        for root in install_roots():
            path = root / rel
            if path.exists() and str(path) not in found:
                found.append(str(path))
    for value in registry_app_paths():
        if Path(value).exists() and value not in found:
            found.append(value)
    return found


def find_executable(preferred: str = "auto", explicit: str | None = None) -> tuple[str, str]:
    """(name, path). ("", "") when nothing usable is installed - the caller shows the state."""
    if explicit:
        return (Path(explicit).stem or "custom"), explicit
    for path in candidates(preferred):
        name = Path(path).name.lower()
        for known, exe in EXE_NAMES.items():
            if name == exe:
                return known, path
        return "custom", path
    return "", ""


def prune_cache(profile: Path) -> int:
    """Delete the cache directories inside a profile. Returns how many were removed."""
    profile = Path(profile)
    removed = 0
    for rel in CACHE_DIRS:
        target = profile / rel
        if not target.exists():
            continue
        try:
            shutil.rmtree(target, ignore_errors=False)
            removed += 1
        except OSError:
            continue                      # a locked file: the next run tries again
    return removed


def wipe_profile(profile: Path) -> bool:
    """The sign-out button: the whole profile goes, cookies included. True when it is gone."""
    profile = Path(profile)
    if not profile.exists():
        return True
    shutil.rmtree(profile, ignore_errors=True)
    return not profile.exists()


def profile_size(profile: Path) -> int:
    total = 0
    for path in Path(profile).rglob("*"):
        try:
            if path.is_file():
                total += path.stat().st_size
        except OSError:
            continue
    return total


@contextlib.contextmanager
def profile_directory(profile: Path, session_mode: str = "persistent"):
    """Yield (path, ephemeral). An ephemeral profile is a temp dir, always removed on the way out."""
    if session_mode == "ephemeral":
        tmp = Path(tempfile.mkdtemp(prefix="moodle-hermes-profile-"))
        try:
            yield tmp, True
        finally:
            shutil.rmtree(tmp, ignore_errors=True)
    else:
        profile = Path(profile)
        profile.mkdir(parents=True, exist_ok=True)
        yield profile, False


def launch(playwright, *, profile: Path, headless: bool = True, executable: str = "",
           downloads: Path | None = None):
    """A persistent context on `profile`, driving `executable` when one is given.

    The bundled Chromium is still the last resort so the tests and a machine without a browser
    keep working; a user-facing run reports "no browser" before it gets here.
    """
    opts: dict = {
        "headless": headless,
        "viewport": {"width": 1400, "height": 900},
        "args": ["--disable-gpu"],          # keep the GPU for other work, as v1 did
    }
    if downloads:
        Path(downloads).mkdir(parents=True, exist_ok=True)
        opts["downloads_path"] = str(downloads)
    if executable:
        return playwright.chromium.launch_persistent_context(str(profile),
                                                             executable_path=executable, **opts)
    return playwright.chromium.launch_persistent_context(str(profile), **opts)


def legacy_profiles(uni_root: Path) -> list[tuple[Path, int]]:
    """v1's in-tree profiles and their sizes. Shown for an offer to delete - never deleted here."""
    uni_root = Path(uni_root)
    out: list[tuple[Path, int]] = []
    for name in (".moodle-profile", ".moodle-ui-profile"):
        path = uni_root / name
        if path.exists():
            out.append((path, profile_size(path)))
    return out
