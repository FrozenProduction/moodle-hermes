#!/usr/bin/env python3
r"""Moodle puller (SAML SSO) - session, course list, and the files behind them.

WHY THIS SHAPE
    The Moodle usually sits behind an IdP (moodle.idp_hosts; SAML2 in the case this was built for),
    so no script can log in: the only thing that completes the flow is you, typing. But the result
    of that login is a cookie, and a dedicated browser profile keeps it. So:
        --login     opens a real window on its own profile; YOU sign in once; it then verifies the
                    session and remembers nothing but the profile on disk.
        --courses   reuses that profile (headless), lists your courses and counts the file links in
                    each. Read-only: it downloads nothing.
    No password, no token, no credential file. The profile directory is the only state, and it lives
    under uni/. NOBODY types your password into anything this program runs.

    Downloads: --sync walks every course, visits every module, and fetches only what we do not
    already hold. De-duplication is by md5 over the WHOLE class tree, so a deck already saved under
    another name is not fetched again; a deck the teacher REVISED (same name, new bytes) is fetched
    and marked as a newer version, never overwriting the old one.

    Material posted as a LINK is not dropped: a Slides deck, a Colab notebook, a Drive doc or a
    YouTube video has nothing to download, so every external link on any module page - and every link
    inside a section summary - is recorded in 00-LINKS.md. Text typed straight into the course page
    (section summaries, labels, warnings, shared-folder passwords) and the body of text-bearing
    modules go to 01-TEXTOS.md. Without those two files that material leaves no trace once the SAML
    session is gone.

    Nothing is filed automatically. Everything new lands in _INBOX/_MOODLE/<course>/<NN section>/ and
    stays there until the inbox is organised - then the filing pass reads .hermes/moodle-sync.json
    and moves each file where it belongs. The class folders are only ever READ by this script.

SETUP (once)
    py -3 -m venv .venv
    .venv\Scripts\python.exe -m pip install playwright
    No browser download: it drives the Edge/Brave/Chrome already installed (executable_path).

USAGE
    python -m moodle_hermes login      sign in once, in a visible window
    python -m moodle_hermes courses    list courses and count files
    python -m moodle_hermes sync       download only what we do not already hold
"""
from __future__ import annotations

import argparse
import datetime
import email.utils
import hashlib
import json
import os
import random
import re
import shutil
import sys
import tempfile
import time
import unicodedata
from pathlib import Path
from urllib.parse import urlsplit, unquote, urljoin

from .. import browser as _browser
from .. import config as _config
from ..paths import (PathEscape, UniPaths, resolve_relative, safe_join,
                     sanitize_folder, sanitize_name)
from ..paths import app_dirs as _app_dirs

# A `--windowed` Windows build has NO console: `sys.stdout is None` makes every print() raise
# `RuntimeError: lost sys.stdout`, and `sys.stdin is None` makes input() raise the same class of
# error for stdin. The app runs this engine inside exactly that build, so both are handled ONCE
# here rather than at ~200 print() sites - and stdin is never faked, because a prompt with nobody
# on the other end must be a designed exit, not a guess (see `stdin_available`).
if sys.stdout is None or sys.stderr is None:
    class _NullStream:                      # a sink with the surface print() and logging touch
        encoding = "utf-8"
        errors = "replace"

        def write(self, data):              # noqa: D401 - the stream protocol, not a docstring
            return len(data)

        def flush(self):
            return None

        def reconfigure(self, **kwargs):
            return None

        def isatty(self):
            return False

    if sys.stdout is None:
        sys.stdout = _NullStream()
    if sys.stderr is None:
        sys.stderr = _NullStream()

# A PT filename printed to a cp1252 console raises UnicodeEncodeError and would kill the run
# halfway through a course. Replace instead of dying.
try:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
except Exception:
    pass

# --- the seams ---------------------------------------------------------------------------------
# Everything below is DERIVED from a config, never hardcoded. `configure()` is the only writer;
# the names keep v1's spelling so every function body stays byte-identical to the version that
# already worked. A module-level default keeps `import` side-effect free and lets the CLI show
# `--help` without a config file.
YEAR = None
UNI: Path = Path(".")                     # uni root, set by configure()
STAGING: Path = Path("_INBOX/_MOODLE")
SYNC_JSON: Path = Path(".hermes/moodle-sync.json")
CACHE_JSON: Path = Path(".hermes/moodle-cache.json")
MD5_CACHE_JSON: Path = Path(".hermes/moodle-md5-cache.json")
COURSES_JSON: Path = Path(".hermes/moodle-courses.json")
DOWNLOADS: Path = Path(".moodle-downloads")
PROFILE: Path = Path(".moodle-profile")
MOODLE: str = ""
CLASSES: dict[str, str] = {}
IDP_HOSTS: tuple[str, ...] = ()
IGNORE_COURSES: tuple[str, ...] = ()
NOT_WORTH_URL: tuple[str, ...] = ()
SKIP_OWN_SUBMISSIONS: bool = False
EXTRA_MD5_ROOTS: tuple[str, ...] = ()
BROWSER_EXECUTABLE: str | None = None
SESSION_MODE: str = "persistent"
DELAY_S: float = 0.3
CANCEL = None                              # threading.Event-like; the app sets it to stop a run
CANCELLED = False                          # sticky: set by request_cancel(), read by the loops
BROWSER_PIDS: list[int] = []                # the browser we launched; the only thing a kill may hit
_PIDS_BEFORE: set[int] = set()


class Cancelled(Exception):
    """The run was stopped on purpose. Not an error: the UI shows "cancelado", not a failure."""


def request_cancel() -> None:
    """Ask the current run to stop, and interrupt a transfer that is already stuck.

    Safe to call from another thread, which is the whole point: the UI's Cancel button runs on a
    different thread from the engine, and a stalled download cannot be unblocked any other way.
    """
    global CANCELLED
    CANCELLED = True
    if CANCEL is not None:
        try:
            CANCEL.set()
        except Exception:
            pass
    if BROWSER_PIDS:
        from ..watchdog import kill_tree
        kill_tree(BROWSER_PIDS)


def cancel_requested() -> bool:
    if CANCELLED:
        return True
    if CANCEL is not None:
        try:
            return bool(CANCEL.is_set())
        except Exception:
            return False
    return False


def reset_cancel() -> None:
    """A new run starts uncancelled."""
    global CANCELLED
    CANCELLED = False
    if CANCEL is not None:
        try:
            CANCEL.clear()
        except Exception:
            pass
OWN_HOSTS: list[str] = []                  # set by configure(); read by the page JS
_browser_paths: list[str] = []
_configured = False

INSTALLED_BROWSER_NAMES = _browser.INSTALLED
BROWSER_LABELS = _browser.DISPLAY_NAMES
_ACTIVE_EPHEMERAL_PROFILE: Path | None = None


def browser_label(name: str) -> str:
    """`edge` -> `Edge`. Delegates to browser.display_name()."""
    return _browser.display_name(name)


def browser_candidates(preferred: str = "auto",
                       explicit: str | None = None) -> list[str]:
    """Installed browsers, preferred first. Delegates to browser.candidates()."""
    return _browser.candidates(preferred=preferred, explicit=explicit)


def found_browser(preferred: str = "auto", explicit: str | None = None) -> tuple[str, str]:
    """(name, path) of the first usable browser, or ('', ''). Delegates to browser.find_executable()."""
    return _browser.find_executable(preferred=preferred, explicit=explicit)


def configure(*, cfg: dict | None = None, uni_root: Path | str | None = None,
              profile: Path | str | None = None, cancel=None) -> dict:
    """Bind the module to a config and a uni root. The only writer of the globals above.

    Called by the CLI and by the app before anything else. Returns the values it bound, so a
    caller can log "where" without re-deriving them.
    """
    global UNI, STAGING, SYNC_JSON, CACHE_JSON, MD5_CACHE_JSON, COURSES_JSON, DOWNLOADS, PROFILE
    global YEAR, MOODLE, CLASSES, IDP_HOSTS, IGNORE_COURSES, NOT_WORTH_URL, SKIP_OWN_SUBMISSIONS, EXTRA_MD5_ROOTS
    global BROWSER_EXECUTABLE, SESSION_MODE, DELAY_S, CANCEL, _browser_paths, _configured
    global OWN_HOSTS

    cfg = cfg if cfg is not None else _config.defaults()
    root = Path(uni_root or (cfg.get("profiles") or [{}])[0].get("uni_root") or ".")
    paths = UniPaths(root.expanduser())

    UNI = paths.root
    STAGING = paths.staging
    SYNC_JSON = paths.sync_json
    CACHE_JSON = paths.cache_json
    MD5_CACHE_JSON = paths.hermes / "moodle-md5-cache.json"
    COURSES_JSON = paths.courses_json
    DOWNLOADS = paths.downloads
    # The profile is the cookie jar, and it belongs to the app, never to the tree being synced.
    # v1 kept it at uni/.moodle-profile; that is exactly what §3D forbids, and a fallback to it
    # here silently recreated it for every caller that did not pass a profile. The default is now
    # the app's own data directory, which is the same path the CLI and the window both pass.
    PROFILE = Path(profile) if profile else _app_dirs().profile

    moodle = cfg.get("moodle") or {}
    MOODLE = (moodle.get("base_url") or "").rstrip("/")
    IDP_HOSTS = tuple(h.strip().lower() for h in (moodle.get("idp_hosts") or []) if h.strip())
    CLASSES = dict(cfg.get("routing") or {})
    raw_year = cfg.get("year")
    YEAR = None if raw_year in (None, "", "auto") else str(raw_year).strip()

    sync = cfg.get("sync") or {}
    NOT_WORTH_URL = tuple(sync.get("skip_url_patterns") or [])
    SKIP_OWN_SUBMISSIONS = bool(sync.get("skip_own_submissions", False))
    IGNORE_COURSES = tuple(sync.get("ignore_courses") or [])
    EXTRA_MD5_ROOTS = tuple(sync.get("extra_md5_roots") or [])
    DELAY_S = float(sync.get("delay_s", 0.3))

    browser = cfg.get("browser") or {}
    BROWSER_EXECUTABLE = browser.get("executable") or None
    SESSION_MODE = browser.get("session_mode", "persistent")
    _browser_paths = browser_candidates(browser.get("preferred", "auto"), BROWSER_EXECUTABLE)
    OWN_HOSTS = _own_hosts()
    _configured = True
    return {"uni": str(UNI), "staging": str(STAGING), "base": MOODLE,
            "profiles": str(PROFILE), "browsers": list(_browser_paths)}


def _base_host() -> str:
    return urlsplit(MOODLE).hostname or ""


def _own_hosts() -> list[str]:
    """Suffixes that count as "our own" inside the page JS: base host plus IdP hosts, bare.

    The JS only uses these to skip links that are navigation rather than material, so a suffix
    is right here - and it is derived, so another university needs no code change.
    """
    out: list[str] = []
    for host in (_base_host(), *IDP_HOSTS):
        h = (host or "").strip().lower()
        if not h:
            continue
        label = h.split(".")[-2:]              # example.pt from elearning.example.pt
        suffix = ".".join(label) if len(label) == 2 else h
        if suffix not in out:
            out.append(suffix)
    return out


def _allowed_hosts() -> tuple[str, ...]:
    """base_url's host plus every IdP host. Navigation and downloads go nowhere else."""
    hosts = [_base_host(), *IDP_HOSTS]
    return tuple(h for h in (x.lower() for x in hosts) if h)


def host_allowed(url: str) -> bool:
    """True when `url` is on base_url's host or an IdP host (sub-domains included)."""
    host = (urlsplit(url).hostname or "").lower()
    if not host:
        return False
    return any(host == allowed or host.endswith("." + allowed) for allowed in _allowed_hosts())


def _uni_root():
    """Kept for callers that only want a guess. `configure()` is what actually binds the tree.

    MOODLE_UNI wins, then a sibling uni/ next to the checkout. There is no Windows default any
    more: an unset root is a question for the user, not a path to invent.
    """
    env = os.environ.get("MOODLE_UNI")
    if env:
        return Path(env)
    here = Path(__file__).resolve().parent
    for candidate in (here, here.parent, here.parent.parent):
        if (candidate / "classes").is_dir():
            return candidate
        if (candidate / "uni").is_dir():
            return candidate / "uni"
    return Path(".")


def _norm(text):
    """Lowercase, unaccented, punctuation to spaces - "Integração" and "integracao" compare equal."""
    s = unicodedata.normalize("NFKD", text or "")
    s = "".join(c for c in s if not unicodedata.combining(c))
    return re.sub(r"[^a-z0-9]+", " ", s.lower()).strip()


def guess_class(name):
    """The short code for a course name as the dashboard spells it.

    The full name is matched first, and a short code only as a WHOLE WORD: plain substring matching
    filed "Undergraduate Programme in Example Studies" under IA, because "ia" sits inside
    "licenciatura" (07/11/2026).
    """
    low = _norm(name)
    for short, full in CLASSES.items():
        if _norm(full) and _norm(full) in low:
            return short
    words = set(low.split())
    for short in CLASSES:
        if short.lower() in words:
            return short
    return ""


def strip_parens(text):
    """The course name without Moodle's trailing parenthetical suffixes.

    "Advanced Topics (ABC (DEG))" -> "Advanced Topics". The parentheses NEST, so a plain regex
    misses the whole group and leaves "ABC (DEG" behind - match the balanced group instead.
    """
    s = (text or "").strip()
    while s.endswith(")"):
        depth = 0
        for i in range(len(s) - 1, -1, -1):
            if s[i] == ")":
                depth += 1
            elif s[i] == "(":
                depth -= 1
                if depth == 0:
                    s = s[:i].strip()
                    break
        else:
            break
    return s


def class_folder(name):
    """The classes/ folder a Moodle course belongs to, or "" when no configured UC matches it.

    Known short codes first; then a folder that is ALREADY on disk whose name is the course name
    without Moodle's trailing "(ABC (DEG))". That second step is what makes a NEW UC work without
    editing this file: create classes/<name>/ and the next run files into it. Nothing is ever
    invented here - a course with no folder stays in the inbox, and says so (09/11/2026).
    """
    short = guess_class(name)
    if short:
        return CLASSES[short]
    stem = strip_parens(name)
    if not stem:
        return ""
    want = _norm(stem)
    try:
        dirs = [d for d in (UNI / "classes").iterdir() if d.is_dir()]
    except OSError:
        return ""
    for d in dirs:
        if _norm(d.name) == want:
            return d.name
    # Unambiguous whole-phrase match: if Moodle adds a year/prefix/suffix to a course title next
    # semester (e.g. "2728 - Inteligência Artificial - TP"), still route when exactly one folder fits.
    partial = [
        d.name for d in dirs
        if len(_norm(d.name)) >= 5 and re.search(rf"\b{re.escape(_norm(d.name))}\b", want)
    ]
    if len(partial) == 1:
        return partial[0]
    return ""


def wanted(course, only):
    """Does this course match --only / the ticked UCs in the app?

    A token matches a short code ("setr") or ANY part of the course name ("sistemas embebidos"),
    unaccented and case-insensitive, so the app can send the names it shows and the .bat can still
    be given a code (09/11/2026).
    """
    if not only:
        return True
    hay = _norm(course.get("name") or "")
    short = (course.get("class") or guess_class(course["name"])).lower()
    for raw in only:
        tok = _norm(raw)
        if tok and (tok == short or tok == hay or re.search(rf"\b{re.escape(tok)}\b", hay)):
            return True
    return False


def rel(path):
    """A path for the manifest: relative to uni/, always with forward slashes.

    str(Path) uses backslashes on Windows, which made the JSON unreadable from the Linux side -
    and every path in a manifest is data, not a display string (07/11/2026).
    """
    try:
        return str(Path(path).relative_to(UNI)).replace("\\", "/")
    except ValueError:
        return str(path).replace("\\", "/")


def slug(text):
    s = re.sub(r"[^\w]+", "-", text or "", flags=re.UNICODE).strip("-").lower()
    return (s or "course")[:60]


def need_playwright():
    try:
        from playwright.sync_api import sync_playwright  # noqa: F401
    except ImportError:
        print("playwright is not installed. Run this once, in a normal terminal:\n")
        print("    python -m pip install playwright")
        print("\nNo browser download is needed: the tool drives the Edge, Brave or Chrome")
        print("that is already installed.")
        raise SystemExit(1)
    from playwright.sync_api import sync_playwright
    return sync_playwright


def open_context(p, headless, state=None):
    """Launch the user's installed browser first (never downloads Chromium).

    Honours SESSION_MODE:
      - 'ephemeral': uses a fresh temporary directory removed in close_context().
      - 'persistent': uses the app's data profile and prunes Chromium caches in close_context().
    """
    global _PIDS_BEFORE, BROWSER_PIDS, _ACTIVE_EPHEMERAL_PROFILE
    if SESSION_MODE == "ephemeral":
        active_profile = Path(tempfile.mkdtemp(prefix="moodle-hermes-profile-"))
        _ACTIVE_EPHEMERAL_PROFILE = active_profile
    else:
        active_profile = PROFILE
        active_profile.mkdir(parents=True, exist_ok=True)
        _ACTIVE_EPHEMERAL_PROFILE = None
    DOWNLOADS.mkdir(parents=True, exist_ok=True)
    opts = {"headless": headless, "viewport": {"width": 1400, "height": 900},
            "args": ["--disable-gpu"],   # headless still costs GPU memory: keep it for the user's apps
            "downloads_path": str(DOWNLOADS)}
    from ..watchdog import descendants
    _PIDS_BEFORE = set(descendants())          # everything above us right now
    exe = next((e for e in (_browser_paths or []) if Path(e).exists()), "")
    if not exe:
        name, exe = found_browser()
        exe = exe if Path(exe).exists() else ""
    if exe:
        print(f"  browser: {Path(exe).name} ({exe})")
        ctx = p.chromium.launch_persistent_context(str(active_profile), executable_path=exe, **opts)
    else:
        print("  browser: playwright's own chromium (no installed browser found)")
        ctx = p.chromium.launch_persistent_context(str(active_profile), **opts)
    # A reused profile restores its previous tabs, which looked like "the bat opens five pages".
    extra = ctx.pages[1:]
    for page in extra:
        try:
            page.close()
        except Exception:
            pass
    if extra:
        print(f"  closed {len(extra)} restored tab(s)")
    # Remember what we spawned, so a cancel has something precise to kill and never touches a
    # browser the user opened themselves. The marker is our own profile path.
    from ..watchdog import browser_processes
    BROWSER_PIDS = browser_processes(_PIDS_BEFORE, str(active_profile))
    return ctx


def close_context(ctx) -> None:
    """Close the browser context and clean up caches or ephemeral profile directories."""
    global _ACTIVE_EPHEMERAL_PROFILE, BROWSER_PIDS
    try:
        ctx.close()
    except Exception:
        pass
    BROWSER_PIDS = []
    if _ACTIVE_EPHEMERAL_PROFILE is not None:
        tmp = _ACTIVE_EPHEMERAL_PROFILE
        _ACTIVE_EPHEMERAL_PROFILE = None
        shutil.rmtree(tmp, ignore_errors=True)
    elif PROFILE.exists():
        _browser.prune_cache(PROFILE)


def capture_cookies(ctx) -> list[dict]:
    """The session cookies a successful login just produced, in RAM only.

    WHY THIS EXISTS
        Moodle's `MoodleSession` and the IdP's session cookies are SESSION cookies: Chromium keeps
        them in memory, not in the profile's `Cookies` file, so `ctx.close()` throws them away. The
        app closes the browser the moment the login window confirms a session, so the next headless
        run started with an empty jar and redirected to the IdP again. That is the whole of the
        "Pré-visualizar lost the session right after Entrar" bug (28/11/2026).

    WHAT IS RETURNED, AND WHAT IS NOT
        Playwright's own cookie dicts, filtered to the hosts this app may talk to. They live on the
        `Api` instance, are never written to a file, never logged, never returned to the page. The
        caller owns their lifetime; `drop_cookies()` is how they are thrown away.
    """
    try:
        raw = ctx.cookies() or []
    except Exception:
        return []
    kept: list[dict] = []
    for cookie in raw:
        if not isinstance(cookie, dict):
            continue
        domain = str(cookie.get("domain") or "").lstrip(".").lower()
        # `host_allowed` takes a URL: the scheme is irrelevant here, only the host is compared.
        if not domain or not host_allowed("https://" + domain + "/"):
            continue
        if not cookie.get("name"):
            continue
        shape = {"name": str(cookie["name"]), "value": str(cookie.get("value") or ""),
                 "domain": str(cookie.get("domain") or domain), "path": str(cookie.get("path") or "/")}
        for key in ("expires", "httpOnly", "secure", "sameSite"):
            if cookie.get(key) is not None:
                shape[key] = cookie[key]
        kept.append(shape)
    return kept


def inject_cookies(ctx, cookies) -> int:
    """Put back the cookies a previous run captured. Returns how many were accepted.

    Host filtering happens here too, not only in `capture_cookies`: the list arrives from a caller
    that may have held it across a config change, and a cookie for a host that is no longer ours
    must not be replayed.
    """
    if not cookies:
        return 0
    safe: list[dict] = []
    for cookie in cookies:
        if not isinstance(cookie, dict) or not cookie.get("name"):
            continue
        domain = str(cookie.get("domain") or "").lstrip(".").lower()
        if not domain or not host_allowed("https://" + domain + "/"):
            continue
        item = {"name": str(cookie["name"]), "value": str(cookie.get("value") or ""),
                "domain": str(cookie.get("domain") or domain), "path": str(cookie.get("path") or "/")}
        for key in ("expires", "httpOnly", "secure", "sameSite"):
            if cookie.get(key) is not None:
                item[key] = cookie[key]
        safe.append(item)
    if not safe:
        return 0
    try:
        ctx.add_cookies(safe)
        return len(safe)
    except Exception:
        # One malformed entry poisons the whole batch: try them one at a time, keep what sticks.
        added = 0
        for item in safe:
            try:
                ctx.add_cookies([item])
                added += 1
            except Exception:
                continue
        return added


def clear_session(ctx) -> None:
    """Best effort: drop every cookie in the context, so a run never inherits a stale jar."""
    try:
        ctx.clear_cookies()
    except Exception:
        pass


def is_logged_in(page, resp=None):
    """True only when the page carries a marker that a GUEST page cannot have.

    A 404 is not a session, a login form is not a session, and a bare course link is not one
    either: Moodle's guest front page lists courses, and the row of course cards on `/my/` looks
    identical before and after signing in. The signals below are rendered only for an
    authenticated user.

    The old version accepted `a[href*="/course/view.php"]` as a positive signal. On a guest page
    that link exists (the site course, the catalogue), so the app decided it held a session, closed
    the login window, and every following run failed with "still not signed in" - the session
    dropping between Entrar and Pré-visualizar (28/11/2026).
    """
    if resp is not None and resp.status >= 400:
        return False
    url = page.url or ""
    if "/login/" in url or any(_host_in(url, h) for h in IDP_HOSTS):
        return False
    # A login form on the page means NOT signed in, whatever else it shows.
    try:
        if page.locator('input[name="username"], input#username, #id_username').count() > 0:
            return False
    except Exception:
        pass
    # A logout link is the one signal Moodle renders for every authenticated theme (Classic, Boost,
    # and Boost's usermenu dropdown all carry one), so it is checked first.
    for sel in ('a[href*="logout"]', '[data-region="usermenu"] .usermenu',
                '.usermenu', 'a[href*="/user/profile.php"]'):
        try:
            if page.locator(sel).count() > 0:
                return True
        except Exception:
            continue
    # Last resort, and only on /my/: a dashboard with material on it and NO sign-in link. A guest
    # page always offers one; an authenticated dashboard never does.
    if "/my/" in url:
        try:
            guest_links = page.locator('a[href*="/login/index.php"], a[href*="/login/"]').count()
            return guest_links == 0
        except Exception:
            return False
    return False


_UNSET = object()


def stdin_available(stream=_UNSET) -> bool:
    """True when a person is actually on the other end of stdin.

    A packaged `--windowed` Windows .exe has `sys.stdin is None`; a pipe or a redirected file has a
    stream that is not a tty. `input()` in either place raises `RuntimeError: lost sys.stdin` and a
    GUI run dies with a traceback instead of saying "sign in first". Both are checked here so no
    caller has to remember the pair.
    """
    if stream is _UNSET:
        stream = sys.stdin
    if stream is None:
        return False
    try:
        return bool(stream.isatty())
    except Exception:
        return False


def interactive_or_exit(*, non_interactive: bool, what: str) -> None:
    """Refuse to prompt when nobody can answer. Raises `NoConsole`, which callers turn into exit 2."""
    if non_interactive or not stdin_available():
        raise NoConsole(what)


class NoConsole(Exception):
    """A run needed a person at a terminal and there is none. Not an error: a clean exit 2.

    The GUI passes `non_interactive=True`; the CLI reaches the same place when a script or a
    `--windowed` build runs it. Both must end with "entra primeiro", never a traceback.
    """


class Unreachable(RuntimeError):
    """A page that cannot be reached. A RuntimeError, so every `except Exception` sees it: as a
    SystemExit it escaped the per-course loop and killed the run with a busy status (audit 09/11)."""


def _parse_retry_after(value: str | None) -> float | None:
    """Parse an HTTP Retry-After header (seconds or HTTP-date), clamped to [1, 30] seconds."""
    if not value:
        return None
    text = str(value).strip()
    if text.isdigit():
        return max(1.0, min(30.0, float(text)))
    try:
        dt = email.utils.parsedate_to_datetime(text)
        wait = dt.timestamp() - time.time()
        return max(1.0, min(30.0, wait))
    except (TypeError, ValueError):
        return None


def goto(page, url, tries=3):
    """Navigate safely with Retry-After / 429 / 503 backoff and clear error messages."""
    for attempt in range(1, tries + 1):
        try:
            resp = page.goto(url, wait_until="domcontentloaded", timeout=60000)
            if resp is not None and resp.status in (429, 503) and attempt < tries:
                retry_s = _parse_retry_after((resp.headers or {}).get("retry-after"))
                wait = retry_s if retry_s is not None else min(16.0, (2 ** attempt) * random.uniform(0.6, 1.2))
                print(f"  ! HTTP {resp.status} (rate limit / busy) — backing off {wait:.1f}s")
                time.sleep(wait)
                continue
            return resp
        except Exception as exc:
            msg = str(exc).splitlines()[0]
            if "ERR_NAME_NOT_RESOLVED" in msg:
                print(f"\n  cannot resolve the host in {url}")
                print("  check the address, or whether you are online.")
                raise Unreachable(f"cannot resolve the host in {url}") from None
            if attempt == tries:
                print(f"\n  could not reach {url}: {msg[:160]}")
                raise Unreachable(f"cannot reach {url}: {msg[:160]}") from None
            time.sleep(min(8.0, attempt * random.uniform(0.8, 1.4)))


def academic_year(today=None):
    """The folder is the academic year: September 2026 starts /2627/. Computed from the calendar,
    because scraping the year picker gave last year when its links were not in the DOM yet (25/10)."""
    d = today or datetime.date.today()
    start = d.year if d.month >= 9 else d.year - 1
    return f"{start % 100:02d}{(start + 1) % 100:02d}"


def _host_in(url: str, host: str) -> bool:
    """True when `url`'s host is `host` or a sub-domain of it. Host-aware, not substring-based:
    "idp.example.pt.evil.com" must not pass."""
    if not host:
        return False
    h = (urlsplit(url).hostname or "").lower()
    host = host.lower().lstrip(".")
    return bool(h) and (h == host or h.endswith("." + host))


def _year_in(url: str) -> str:
    """The academic year in a URL, derived from base_url's host. "" when there is none.

    v1 matched the literal host; this escapes whatever base_url says, so a different university
    keeps working without editing a regex.
    """
    host = _base_host()
    if not host:
        return ""
    m = re.search(re.escape(host) + r"/(\d{4})/", url or "")
    return m.group(1) if m else ""


def find_base(page, year=None):
    """The year folder the courses live in (e.g. /2627/), or MOODLE itself for root-mounted sites.

    Each academic year may be a SEPARATE Moodle with its own session cookie, so a bounce to the IdP
    is not "wrong year" - it means that folder exists and wants a login. Only a 404 disqualifies a
    year. When the portal uses no year subfolders at all, fall back cleanly to MOODLE root.
    """
    if year is None and re.search(r"/\d{4}$", MOODLE):
        return MOODLE
    want = year or academic_year()
    resp = goto(page, f"{MOODLE}/{want}/")
    if resp is None or resp.status != 404:
        return f"{MOODLE}/{want}"

    # That year does not exist yet (or this Moodle does not use year folders): inspect the portal root.
    resp_root = goto(page, MOODLE + "/")
    years = set()
    for a in page.locator("a[href]").all():
        try:
            href = a.get_attribute("href") or ""
        except Exception:
            continue
        full = urljoin(page.url or MOODLE, href)     # the picker links relatively: "/2627/"
        m = _year_in(full)
        if m:
            years.add(m)
    m = _year_in(page.url or "")
    if m:
        years.add(m)
    if years:
        return f"{MOODLE}/{max(years)}"
    if resp_root is None or resp_root.status < 400:
        return MOODLE
    return f"{MOODLE}/{want}"


USER_SEL = ('#username, input[name="j_username"], input[name="username"], input[type="email"], '
            'input[autocomplete="username"]')
PASS_SEL = 'input[type="password"]'
GO_SEL = ('button[type="submit"], input[type="submit"], button:has-text("Login"), '
          'button:has-text("Entrar")')


def login_with_credentials(page, email, password, timeout_ms=25000):
    """Type the account into the IdP form and submit.

    Nothing is stored and nothing is printed: the password lives in this call only, in the browser
    window he can see, on the real IdP page. If the form is not where it used to be, returns
    False and the caller falls back to signing in by hand.
    """
    try:
        page.wait_for_selector(USER_SEL, timeout=timeout_ms)
    except Exception:
        return False
    try:
        page.fill(USER_SEL, email)
        page.fill(PASS_SEL, password)
        try:
            page.click(GO_SEL, timeout=5000)
        except Exception:
            page.press(PASS_SEL, "Enter")
        # A real submit navigates (IdP POST -> redirect -> Moodle). That wait can lose the race and
        # raise; the credentials are already in and submitted, so it must not be reported as failure.
        # The caller decides with is_logged_in(), which is the only thing that knows the session.
        try:
            page.wait_for_load_state("domcontentloaded", timeout=timeout_ms)
        except Exception:
            pass
        return True
    except Exception:
        return False


def cmd_login(sync_playwright, also_courses=False, non_interactive: bool = False):
    with sync_playwright() as p:
        ctx = open_context(p, headless=False)
        page = ctx.new_page()
        resp = goto(page, MOODLE)
        if resp and resp.status >= 400:
            print(f"  HTTP {resp.status} from {MOODLE} - a firewall or a wrong path")
        if "Web Application Firewall" in (page.title() or ""):
            print("  the site's firewall refused this browser. Close it and run it again - the real")
            print("  Brave usually gets through; a second attempt often does.")
            close_context(ctx)
            raise SystemExit(3)
        base = find_base(page, YEAR)
        print(f"  base   : {base}")
        goto(page, base + "/my/")          # this bounces to the IdP login page
        print(f"\nA browser window is open on its own profile ({PROFILE}).")
        print("Sign in with your own account - you should land on the year dashboard.")
        # The app drives its own login loop and never reaches this function; a `--windowed` build
        # or a scripted run lands here with no console, and must say so instead of raising
        # RuntimeError: lost sys.stdin out of input().
        try:
            interactive_or_exit(non_interactive=non_interactive, what="login")
        except NoConsole:
            print("\n  no console to wait on: sign in in the window that just opened, then run")
            print("  the app or `moodle-hermes courses` again.")
            close_context(ctx)
            return 2
        input("\nWhen the dashboard is showing, come back here and press Enter... ")
        resp = goto(page, base + "/my/")
        ok = is_logged_in(page, resp)
        print(f"  base   : {base}")
        print(f"  url    : {page.url}")
        print(f"  status : {resp.status if resp else '?'}")
        print(f"  title : {page.title()[:80]}")
        print("  session:", "ALIVE - --courses will work now" if ok else "NOT logged in")
        if ok:
            if also_courses:
                print("\nContinuing in the SAME browser session - no second login needed...\n")
                res = scan_courses(page, base)
                close_context(ctx)
                return res
        close_context(ctx)
        return 0 if ok else 2



def course_links(page):
    """Every course anchor on the page, de-duplicated by href.

    A course anchor with NO text is still a course: Moodle 4 renders the card image as the link and
    the name in a sibling heading. Dropping those links is how a dashboard with 5 UCs read as
    1 course and nothing downloaded (07/11/2026).
    """
    try:
        raw = page.evaluate(COURSE_LINKS_JS) or []
    except Exception:
        raw = []
    out, by_href = [], {}
    for c in raw:
        href = (c.get("href") or "").strip()
        name = clean_course_name(c.get("name") or "")
        if not href:
            continue
        if name.lower() in NAME_LABELS:
            name = ""          # the label alone is not a name: fall back to course-<id> below
        if href in by_href:
            old = by_href[href]
            if name and not name.startswith("course-") and len(name) > len(old["name"]):
                old["name"] = name
            continue
        if not name:
            m = re.search(r"[?&]id=(\d+)", href)
            name = f"course-{m.group(1)}" if m else href
        entry = {"name": name, "url": href}
        by_href[href] = entry
        out.append(entry)
    return out


def inspect_dir():
    """Resolved at call time, so a caller that redirects UNI (the tests) keeps its dumps inside it."""
    return UNI / ".hermes" / "moodle-inspect"


def dump(page, name):
    """Keep the page we actually saw, so a wrong selector can be fixed from evidence later."""
    try:
        target = inspect_dir()
        target.mkdir(parents=True, exist_ok=True)
        (target / f"{name}.html").write_text(page.content(), encoding="utf-8")
    except Exception:
        pass


def wait_courses(page, timeout_ms=25000):
    """Moodle 4 fills the course list with JS after the HTML arrives.

    The page ships skeleton cards inside data-region="courses-view" plus data-totalcoursecount;
    reading the DOM on domcontentloaded sees that shell, finds only the site course in the nav, and
    reports one course out of nine (07/11/2026). Wait for the real cards.
    """
    sel = (
        '[data-region="course-view-content"] a[href*="/course/view.php"], '
        '[data-region="courses-view"] a[href*="/course/view.php"], '
        '.course-listitem a[href*="/course/view.php"], '
        '.dashboard-card a[href*="/course/view.php"]'
    )
    try:
        page.wait_for_function("s => document.querySelectorAll(s).length > 0", arg=sel, timeout=timeout_ms)
    except Exception:
        pass
    # the block shows 12 at a time; more than that and the rest stay behind a button
    for _ in range(10):
        try:
            more = page.locator('[data-region="courses-view"] button[data-action="show-more-courses"], '
                                '[data-region="courses-view"] .show-more-courses').first
            if more.count() == 0 or not more.is_visible():
                break
            more.click()
            page.wait_for_timeout(700)
        except Exception:
            break


def course_count_shown(page):
    """The block's own declared total, so a short list can be reported instead of silently used."""
    try:
        return page.evaluate("""() => {
          const r = document.querySelector('[data-region="courses-view"]');
          return r ? (parseInt(r.getAttribute('data-totalcoursecount') || '0', 10) || 0) : 0;
        }""") or 0
    except Exception:
        return 0


def all_course_links(page, base, verbose=True, dump_pages=False):
    """Read enrolled courses from the dashboard, falling back to grouping=all and the catalogue.

    Only dumps raw HTML to .hermes/moodle-inspect/ when `dump_pages=True` (explicit `inspect`),
    skips reloading /my/courses.php when the caller is already on it, and skips the second dashboard
    navigation when the first view already lists every declared UC.
    """
    found = {}
    for i, path in enumerate(("/my/courses.php", "/my/courses.php?grouping=all")):
        cur_url = ""
        try:
            cur_url = page.url or ""
        except Exception:
            cur_url = ""
        already_here = (
            i == 0
            and cur_url.rstrip("/").endswith("/my/courses.php")
            and "grouping=" not in cur_url
            and is_logged_in(page, None)
        )
        if not already_here:
            try:
                resp = goto(page, base + path)
            except (SystemExit, Unreachable):
                continue
            if not is_logged_in(page, resp):
                continue
        wait_courses(page)
        if dump_pages:
            dump(page, "dashboard" + ("-all" if i else ""))
        links = course_links(page)
        declared = course_count_shown(page)
        if verbose:
            extra = f" of {declared} the block declares" if declared else ""
            print(f"  {path:32} {len(links)} course link(s){extra}")
            if declared and len(links) < declared:
                print(f"     ! the site says {declared} but only {len(links)} were read - "
                      f"the block may have paginated")
        for c in links:
            found.setdefault(c["url"], c)
        if i == 0 and declared and len(links) >= declared:
            break
    if len(found) < 2:
        if verbose:
            print("  the dashboard shows almost nothing - trying the course catalogue")
        try:
            goto(page, base + "/course/index.php")
            if dump_pages:
                dump(page, "catalogue")
            for c in course_links(page):
                found.setdefault(c["url"], c)
            if verbose:
                print(f"  /course/index.php                {len(found)} course(s) in total")
        except (SystemExit, Unreachable):
            pass
    return list(found.values())


def scan_courses(page, base, fast: bool = False):
    """List enrolled courses and (unless `fast=True`) count direct file links in each."""
    resp = goto(page, base + "/my/courses.php")
    if not is_logged_in(page, resp):
        print("not logged in (or the IdP session expired). Sign in again via `moodle-hermes login` or the app.")
        return 2
    courses = all_course_links(page, base)
    print(f"courses found: {len(courses)}\n")
    if fast:
        save_course_inventory(courses)
        print(f"written: {COURSES_JSON}")
        return 0
    report = []
    for i, c in enumerate(courses, 1):
        goto(page, c["url"])
        files = page.locator('a[href*="pluginfile.php"]')
        n = files.count()
        sample = []
        for k in range(min(n, 400)):
            try:
                label = (files.nth(k).inner_text() or "").strip().splitlines()
            except Exception:
                label = []
            if label:
                sample.append(label[0][:90])
        guess = guess_class(c["name"])
        print(f"  {i}. {c['name']}")
        print(f"     files: {n}   folder guess: {guess or '?'}")
        report.append({"name": c["name"], "url": c["url"], "files": n,
                       "class_short": guess, "sample": sample[:5]})
        time.sleep(0.35 * random.uniform(0.8, 1.2))
    COURSES_JSON.parent.mkdir(parents=True, exist_ok=True)
    COURSES_JSON.write_text(json.dumps(report, indent=2, ensure_ascii=False), encoding="utf-8")
    print(f"\nwritten: {COURSES_JSON}")
    return 0


def cmd_courses(sync_playwright, non_interactive: bool = False, cookies=None, fast: bool = False):
    """List the courses. `cookies` are the in-RAM session cookies a login just captured.

    Returns 2 - not a traceback - when there is no session: the page then shows its own
    `view-session-expired`, which is a designed state with an Entrar button.
    """
    with sync_playwright() as p:
        ctx = open_context(p, headless=True)
        try:
            if cookies:
                inject_cookies(ctx, cookies)
            page = ctx.new_page()
            base = find_base(page, YEAR)
            print(f"  base   : {base}")
            code = scan_courses(page, base, fast=fast)
            return code
        finally:
            close_context(ctx)


def cmd_where(sync_playwright):
    """Map the site instead of assuming where Moodle lives. Prints status + title per path."""
    paths = ("/", "/my/", "/moodle/", "/login/index.php", "/moodle/login/index.php", "/user/profile.php")
    with sync_playwright() as p:
        ctx = open_context(p, headless=True)
        try:
            page = ctx.new_page()
            for path in paths:
                try:
                    resp = page.goto(MOODLE + path, wait_until="domcontentloaded", timeout=45000)
                    code = resp.status if resp else "?"
                except Exception as exc:
                    print(f"  {path:24} ERROR {str(exc).splitlines()[0][:70]}")
                    continue
                try:
                    title = (page.title() or "")[:70]
                except Exception:
                    title = ""
                print(f"  {path:24} {code}  {title}")
                if path == "/":
                    hrefs = []
                    for a in page.locator("a[href]").all()[:40]:
                        try:
                            hrefs.append((a.get_attribute("href") or "")[:70])
                        except Exception:
                            pass
                    print("    links on / :", hrefs[:12])
        finally:
            close_context(ctx)
        return 0


# --- --sync: download only what the class folders do not already have (07/11/2026) ------------
#
# The rule this implements: the tree is the dedupe key, not the filename. A file already saved
# under any name in that class folder is not downloaded again; a teacher's revised deck (same
# name, new bytes) is never overwritten - it lands beside the old one with the md5 in the name.

RESERVED = {"CON", "PRN", "AUX", "NUL"} | {f"COM{i}" for i in range(1, 10)} | {f"LPT{i}" for i in range(1, 10)}


def safe_name(name):
    """A filename a Windows profile can hold. The rule lives in paths.sanitize_name() so the
    engine and the filing step cannot drift apart: stem[:150] + extension, v1's exact rule."""
    return sanitize_name(name)


def filename_of(resp, url):
    """Moodle sends the real name in Content-Disposition; the URL path is the fallback."""
    cd = ""
    try:
        cd = (resp.headers or {}).get("content-disposition", "") or ""
    except Exception:
        pass
    m = re.search(r"filename\*=UTF-8''([^;]+)", cd, re.I) or re.search(r'filename="?([^";]+)"?', cd, re.I)
    if m:
        return unquote(m.group(1).strip())
    last = unquote((url or "").split("?")[0].rstrip("/").split("/")[-1])
    return last or "file"


def _safe_extra_roots():
    """sync.extra_md5_roots resolved inside uni/. A root that escapes is dropped, with a warning.

    Hashing walks a tree, so an unchecked root is read access to anywhere on the disk. The check
    lives here rather than at the call sites so it cannot be forgotten.
    """
    out = []
    for extra in EXTRA_MD5_ROOTS:
        try:
            out.append(resolve_relative(UNI, extra))
        except Exception as exc:
            print(f"  ! ignored md5 root {extra!r}: {exc}")
    return out


def md5_file(path, chunk=1 << 20):
    h = hashlib.md5()
    with open(path, "rb") as fh:
        for block in iter(lambda: fh.read(chunk), b""):
            h.update(block)
    return h.hexdigest()


# Build trees and working clones are machinery, never a teacher's file: one build folder alone
# is 11.7k files of gem5 source plus a git clone, and hashing it once per run cost more than the whole
# pull (measured 09/11/2026). A directory that holds a .git is somebody's checkout, so it is skipped
# whole. The cost of being wrong is one re-download, never a lost file.
MACHINERY_DIRS = {"build", "m5out", "node_modules", "__pycache__", ".git", ".gradle", "_obsoleto"}


def _load_md5_cache() -> dict[str, list]:
    try:
        data = json.loads(MD5_CACHE_JSON.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except Exception:
        return {}


def _save_md5_cache(cache: dict[str, list]) -> None:
    try:
        MD5_CACHE_JSON.parent.mkdir(parents=True, exist_ok=True)
        tmp = MD5_CACHE_JSON.with_suffix(".json.tmp")
        tmp.write_text(json.dumps(cache, ensure_ascii=False), encoding="utf-8")
        os.replace(tmp, MD5_CACHE_JSON)
    except Exception:
        pass


def md5_index(root, cache: dict[str, list] | None = None):
    """md5 -> path for every file already kept anywhere under this class folder."""
    idx = {}
    if not root.exists():
        return idx
    for dirpath, dirnames, filenames in os.walk(root):
        keep = []
        for d in dirnames:
            if d.lower() in MACHINERY_DIRS:
                continue
            if os.path.isdir(os.path.join(dirpath, d, ".git")):
                continue                      # a working clone, not course material
            keep.append(d)
        dirnames[:] = keep
        for fn in filenames:
            p = Path(dirpath) / fn
            try:
                if cache is not None:
                    st = p.stat()
                    key = rel(p)
                    hit = cache.get(key)
                    if (isinstance(hit, list) and len(hit) == 3
                            and hit[0] == st.st_size and hit[1] == st.st_mtime_ns and hit[2]):
                        idx.setdefault(hit[2], p)
                        continue
                    digest = md5_file(p)
                    cache[key] = [st.st_size, st.st_mtime_ns, digest]
                    idx.setdefault(digest, p)
                else:
                    idx.setdefault(md5_file(p), p)
            except OSError:
                continue
    return idx


# One evaluate per page instead of one call per node: a course page has hundreds of anchors and
# the Python<->JS chatter was the whole cost of the run (07/11/2026).
# These are RAW strings on purpose: the JS needs a literal backslash-n and a literal \d, and a
# normal Python string turns them into a newline and a "d". Through two layers of quoting that
# silently produced split('\\n') and /(\\d+)/ - a split that never splits and a regex that never
# matches (07/11/2026).
HARVEST_JS = r"""() => {
  const out = [], seen = new Set();
  document.querySelectorAll('a[href],img[src],source[src],object[data],embed[src],iframe[src]')
    .forEach(el => {
      const v = el.getAttribute('href') || el.getAttribute('src') || el.getAttribute('data') || '';
      if (v.indexOf('pluginfile.php') === -1) return;
      if (v.indexOf('/user/icon/') !== -1) return;   // a teacher's avatar, not course material
      const abs = new URL(v, document.baseURI).href;
      if (!seen.has(abs)) { seen.add(abs); out.push(abs); }
    });
  return out;
}"""

# A 'resource' module is a FILE behind a redirect, and how Moodle delivers it depends on the display
# mode the teacher picked: "download" raises a browser download, but "open"/"embed" leaves the page
# on Chromium's PDF viewer - no download event, no pluginfile link in the DOM, no heading. 18 worksheet
# files vanished that way on 09/11/2026 (the manifest had empty titles and zero files). Asking for
# the headers and aborting the body gives the real URL and its type, for every display mode.
RESOLVE_JS = r"""async (u) => {
  const ac = new AbortController();
  try {
    const r = await fetch(u, {redirect: 'follow', credentials: 'include', signal: ac.signal});
    const out = {url: r.url, status: r.status,
                 ctype: (r.headers.get('content-type') || '').toLowerCase(),
                 cd: (r.headers.get('content-disposition') || ''),
                 len: (r.headers.get('content-length') || ''),
                 lm: (r.headers.get('last-modified') || ''),
                 etag: (r.headers.get('etag') || '')};
    ac.abort();                     // headers only: the bytes are fetched on purpose, later
    return out;
  } catch (e) { return {url: '', status: 0, ctype: '', error: String(e)}; }
}"""


def resolve_target(page, url):
    """(final url, content-type) for a module URL, without rendering or keeping the body."""
    try:
        r = page.evaluate(RESOLVE_JS, url) or {}
    except Exception:
        return "", ""
    return (r.get("url") or ""), (r.get("ctype") or "")


def url_name(url):
    """The filename Moodle puts at the end of a pluginfile URL."""
    return safe_name(unquote((url or "").split("?")[0].rstrip("/").split("/")[-1]))


SECTIONS_JS = r"""([ownHosts]) => {
  const all = Array.from(document.querySelectorAll('li.section, [data-for="section"], .course-section'));
  const top = all.filter(el => !all.some(other => other !== el && other.contains(el)));
  return top.map((s, i) => {
  const h = s.querySelector('.sectionname, h3, .section-title');
  const name = ((h && h.innerText) || '').trim().split('\n')[0].slice(0, 80);
  const mods = [], modTitles = {};
  s.querySelectorAll('a[href*="/mod/"]').forEach(a => {
    const u = a.href;
    if (!/\/mod\/[a-z]+\/view\.php/.test(u)) return;
    mods.push(u);
    if (!modTitles[u]) {
      const clone = a.cloneNode(true);
      clone.querySelectorAll('.sr-only, .accesshide, .visually-hidden, [class*="sr-only"]').forEach(n => n.remove());
      const t = (clone.innerText || clone.textContent || '').trim().split('\n')[0].slice(0, 120);
      if (t) modTitles[u] = t;
    }
  });
  const links = [];
  s.querySelectorAll('a[href^="http"]').forEach(a => {
    const u = a.href;
    if (u.indexOf('pluginfile.php') !== -1) return;
    if (ownHosts.some(h => u.indexOf(h) !== -1)) return;   // our own Moodle/IdP: navigation, not material
    links.push({url: u.slice(0, 500), label: (a.innerText || '').trim().split('\n')[0].slice(0, 90)});
  });
  const text = (s.innerText || '').replace(/\r/g, '').split('\n').map(l => l.trimEnd()).join('\n').replace(/\n{3,}/g, '\n\n').trim().slice(0, 6000);
  return {name: name.trim() || ('section-' + i), mods: mods, mod_titles: modTitles, links: links, text: text};
  });
}"""

BATCH_RESOLVE_JS = r"""async ([urls, ownHosts, concurrency, delayMs]) => {
  const out = {};
  const hosts = Array.isArray(ownHosts) ? ownHosts : [];
  let idx = 0, backoffUntil = 0, wafTripped = false;
  const baseDelay = Math.max(0, Number(delayMs) || 0);
  const sleep = (ms) => ms > 0 ? new Promise(res => setTimeout(res, ms)) : Promise.resolve();
  const parseRetry = (h) => {
    if (!h) return 0;
    const n = Number(h);
    if (Number.isFinite(n) && n > 0) return Math.min(30000, Math.max(1000, n * 1000));
    const ts = Date.parse(h);
    return Number.isFinite(ts) ? Math.min(30000, Math.max(1000, ts - Date.now())) : 0;
  };
  const workers = Array.from({length: Math.min(concurrency || 3, urls.length)}, async () => {
    while (idx < urls.length && !wafTripped) {
      const u = urls[idx++];
      try {
        if (new URL(u, document.baseURI).host !== location.host) { out[u] = {url: '', status: 0, ctype: ''}; continue; }
      } catch (e) { out[u] = {url: '', status: 0, ctype: ''}; continue; }
      for (let attempt = 0; attempt < 3; attempt++) {
        const wait = backoffUntil - Date.now();
        if (wait > 0) await sleep(wait);
        const ac = new AbortController();
        try {
          const r = await fetch(u, {redirect: 'follow', credentials: 'include', signal: ac.signal});
          if (r.status === 429 || r.status === 503) {
            const ra = parseRetry(r.headers.get('retry-after')) || Math.min(16000, (1200 * (2 ** attempt)) * (0.6 + Math.random() * 0.6));
            ac.abort();
            backoffUntil = Math.max(backoffUntil, Date.now() + ra);
            if (attempt < 2) continue;
            out[u] = {url: '', status: r.status, ctype: '', rate_limited: true};
            break;
          }
          if (r.status === 403) {
            ac.abort();
            wafTripped = true;
            out[u] = {url: '', status: 403, ctype: '', waf: true};
            break;
          }
          const ctype = (r.headers.get('content-type') || '').toLowerCase();
          let sameHost = false;
          try { sameHost = new URL(r.url).host === location.host; } catch (e) {}
          if (r.ok && ctype.includes('text/html') && sameHost) {
            // HTML-wrapped /mod/resource/ (embed/popup/open display mode): parse right here so we
            // avoid aborting and falling back to a slow sequential page.goto() navigation.
            const html = await r.text();
            const doc = new DOMParser().parseFromString(html, 'text/html');
            if ((doc.title || '').includes('Web Application Firewall')) {
              wafTripped = true;
              out[u] = {url: r.url, status: 403, ctype, ok: false, waf: true};
              break;
            }
            const tEl = doc.querySelector('.page-header-headings h1, .page-header-headings, h1');
            const title = ((tEl && tEl.textContent) || doc.title || '').trim().split('\n')[0].slice(0, 120);
            const root = doc.querySelector('#region-main, [role="main"]') || doc.body;
            const ext = [], seenExt = new Set();
            const files = [], seenFiles = new Set();
            if (root) {
              root.querySelectorAll('a[href^="http"]').forEach(a => {
                const h = a.getAttribute('href') || '';
                if (!/^https?:/i.test(h) || h.indexOf('pluginfile.php') !== -1) return;
                if (h.indexOf(location.host) !== -1 || hosts.some(x => h.indexOf(x) !== -1)) return;
                if (!seenExt.has(h)) { seenExt.add(h); ext.push({url: h.slice(0, 500), label: (a.textContent || '').trim().split('\n')[0].slice(0, 90)}); }
              });
              root.querySelectorAll('a[href],img[src],source[src],object[data],embed[src],iframe[src]').forEach(el => {
                const v = el.getAttribute('href') || el.getAttribute('src') || el.getAttribute('data') || '';
                if (v.indexOf('pluginfile.php') === -1 || v.indexOf('/user/icon/') !== -1) return;
                try {
                  const abs = new URL(v, r.url).href;
                  if (!seenFiles.has(abs)) { seenFiles.add(abs); files.push(abs); }
                } catch (e) {}
              });
            }
            out[u] = {url: r.url, status: r.status, ctype, ok: true, title, text: '', ext, files};
            break;
          }
          out[u] = {
            url: r.url, status: r.status,
            ctype,
            cd: (r.headers.get('content-disposition') || ''),
            len: (r.headers.get('content-length') || ''),
            lm: (r.headers.get('last-modified') || ''),
            etag: (r.headers.get('etag') || ''),
          };
          ac.abort();
          break;
        } catch (e) {
          out[u] = {url: '', status: 0, ctype: ''};
          break;
        }
      }
      if (baseDelay > 0 && idx < urls.length && !wafTripped) {
        await sleep(baseDelay * (0.75 + Math.random() * 0.5));
      }
    }
  });
  await Promise.all(workers);
  return out;
}"""

BATCH_HEAD_JS = r"""async ([urls, concurrency, delayMs]) => {
  const out = {};
  let idx = 0, backoffUntil = 0, wafTripped = false;
  const baseDelay = Math.max(0, Number(delayMs) || 0);
  const sleep = (ms) => ms > 0 ? new Promise(res => setTimeout(res, ms)) : Promise.resolve();
  const parseRetry = (h) => {
    if (!h) return 0;
    const n = Number(h);
    if (Number.isFinite(n) && n > 0) return Math.min(30000, Math.max(1000, n * 1000));
    const ts = Date.parse(h);
    return Number.isFinite(ts) ? Math.min(30000, Math.max(1000, ts - Date.now())) : 0;
  };
  const workers = Array.from({length: Math.min(concurrency || 3, urls.length)}, async () => {
    while (idx < urls.length && !wafTripped) {
      const u = urls[idx++];
      try {
        if (new URL(u, document.baseURI).host !== location.host) { out[u] = {status: 0}; continue; }
      } catch (e) { out[u] = {status: 0}; continue; }
      for (let attempt = 0; attempt < 3; attempt++) {
        const wait = backoffUntil - Date.now();
        if (wait > 0) await sleep(wait);
        try {
          const r = await fetch(u, {method: 'HEAD', credentials: 'include'});
          if (r.status === 429 || r.status === 503) {
            const ra = parseRetry(r.headers.get('retry-after')) || Math.min(16000, (1200 * (2 ** attempt)) * (0.6 + Math.random() * 0.6));
            backoffUntil = Math.max(backoffUntil, Date.now() + ra);
            if (attempt < 2) continue;
            out[u] = {status: r.status, rate_limited: true};
            break;
          }
          if (r.status === 403) { wafTripped = true; out[u] = {status: 403, waf: true}; break; }
          out[u] = r.ok ? {
            status: r.status,
            ctype: (r.headers.get('content-type') || '').toLowerCase(),
            cd: r.headers.get('content-disposition') || '',
            len: r.headers.get('content-length') || '',
            lm: r.headers.get('last-modified') || '',
            etag: r.headers.get('etag') || '',
          } : {status: r.status};
          break;
        } catch (e) { out[u] = {status: 0}; break; }
      }
      if (baseDelay > 0 && idx < urls.length && !wafTripped) {
        await sleep(baseDelay * (0.75 + Math.random() * 0.5));
      }
    }
  });
  await Promise.all(workers);
  return out;
}"""

FETCH_MOD_JS = r"""async ([urls, ownHosts, concurrency, delayMs]) => {
  const out = {};
  let idx = 0, backoffUntil = 0, wafTripped = false;
  const baseDelay = Math.max(0, Number(delayMs) || 0);
  const sleep = (ms) => ms > 0 ? new Promise(res => setTimeout(res, ms)) : Promise.resolve();
  const parseRetry = (h) => {
    if (!h) return 0;
    const n = Number(h);
    if (Number.isFinite(n) && n > 0) return Math.min(30000, Math.max(1000, n * 1000));
    const ts = Date.parse(h);
    return Number.isFinite(ts) ? Math.min(30000, Math.max(1000, ts - Date.now())) : 0;
  };
  const workers = Array.from({length: Math.min(concurrency || 2, urls.length)}, async () => {
    while (idx < urls.length && !wafTripped) {
      const u = urls[idx++];
      try {
        if (new URL(u, document.baseURI).host !== location.host) { out[u] = {ok: false}; continue; }
      } catch (e) { out[u] = {ok: false}; continue; }
      for (let attempt = 0; attempt < 3; attempt++) {
        const wait = backoffUntil - Date.now();
        if (wait > 0) await sleep(wait);
        try {
          const r = await fetch(u, {redirect: 'follow', credentials: 'include'});
          if (r.status === 429 || r.status === 503) {
            const ra = parseRetry(r.headers.get('retry-after')) || Math.min(16000, (1200 * (2 ** attempt)) * (0.6 + Math.random() * 0.6));
            backoffUntil = Math.max(backoffUntil, Date.now() + ra);
            if (attempt < 2) continue;
            out[u] = {ok: false, rate_limited: true};
            break;
          }
          if (r.status === 403) { wafTripped = true; out[u] = {ok: false, waf: true}; break; }
          const ctype = (r.headers.get('content-type') || '').toLowerCase();
          if (!r.ok || !ctype.includes('text/html') || new URL(r.url).host !== location.host) {
            out[u] = {ok: false}; break;
          }
          const html = await r.text();
          const doc = new DOMParser().parseFromString(html, 'text/html');
          if ((doc.title || '').includes('Web Application Firewall')) {
            wafTripped = true;
            out[u] = {ok: false, waf: true};
            break;
          }
          const tEl = doc.querySelector('.page-header-headings h1, .page-header-headings, h1');
          const title = ((tEl && tEl.textContent) || doc.title || '').trim().split('\n')[0].slice(0, 120);
          const root = doc.querySelector('#region-main, [role="main"]') || doc.body;
          const ext = [], seenExt = new Set();
          const files = [], seenFiles = new Set();
          if (root) {
            root.querySelectorAll('a[href^="http"]').forEach(a => {
              const h = a.getAttribute('href') || '';
              if (!/^https?:/i.test(h) || h.indexOf('pluginfile.php') !== -1) return;
              if (h.indexOf(location.host) !== -1 || ownHosts.some(x => h.indexOf(x) !== -1)) return;
              if (!seenExt.has(h)) { seenExt.add(h); ext.push({url: h.slice(0, 500), label: (a.textContent || '').trim().split('\n')[0].slice(0, 90)}); }
            });
            root.querySelectorAll('a[href],img[src],source[src],object[data],embed[src],iframe[src]').forEach(el => {
              const v = el.getAttribute('href') || el.getAttribute('src') || el.getAttribute('data') || '';
              if (v.indexOf('pluginfile.php') === -1 || v.indexOf('/user/icon/') !== -1) return;
              try {
                const abs = new URL(v, r.url).href;
                if (!seenFiles.has(abs)) { seenFiles.add(abs); files.push(abs); }
              } catch (e) {}
            });
          }
          const textRoot = doc.querySelector('#page-content, #region-main, [role="main"]') || doc.body;
          let text = '';
          if (textRoot) {
            const clone = textRoot.cloneNode(true);
            clone.querySelectorAll('[data-region="courseindex"], .courseindex, .drawer, #nav-drawer, nav, .breadcrumb').forEach(n => n.remove());
            text = (clone.textContent || '').replace(/\r/g, '').split('\n').map(l => l.trimEnd()).join('\n').replace(/\n{3,}/g, '\n\n').trim().slice(0, 20000);
          }
          out[u] = {ok: true, title, text, ext, files};
          break;
        } catch (e) { out[u] = {ok: false}; break; }
      }
      if (baseDelay > 0 && idx < urls.length && !wafTripped) {
        await sleep(baseDelay * (0.75 + Math.random() * 0.5));
      }
    }
  });
  await Promise.all(workers);
  return out;
}"""

MODS_JS = r"""() => Array.from(document.querySelectorAll('a[href*="/mod/"]'))
  .map(a => a.href).filter(u => /\/mod\/[a-z]+\/view\.php/.test(u))"""

# A teacher can post material as a LINK, not a file: a Slides deck, a Colab notebook, a YouTube
# video, a doc on Drive. Nothing to download, but it is still material we do not have. Every link
# that leaves Moodle is recorded, from ANY module page, not just mod/url (07/11/2026).
EXTERNAL_LINKS_JS = r"""([ownHosts]) => {
  // only the main content region: the theme footer carries the university's social links and they
  // were landing in the index as if a teacher had posted them (07/11/2026)
  const root = document.querySelector('#region-main, [role="main"]') || document.body;
  const out = [], seen = new Set();
  root.querySelectorAll('a[href^="http"]').forEach(a => {
    const h = a.href;
    if (!/^https?:/i.test(h)) return;
    if (h.indexOf('pluginfile.php') !== -1) return;
    if (h.indexOf(location.host) !== -1) return;
    if (ownHosts.some(x => h.indexOf(x) !== -1)) return;   // Moodle/IdP cross-links: navigation
    if (seen.has(h)) return;
    seen.add(h);
    out.push({url: h.slice(0, 500), label: (a.innerText || '').trim().split('\n')[0].slice(0, 90)});
  });
  return out;
}"""

ACTIVITY_JS = r"""() => {
  const t = document.querySelector('.page-header-headings h1, .page-header-headings, h1');
  return {title: ((t && t.innerText) || document.title || '').trim().split('\n')[0].slice(0, 120)};
}"""

# The text a teacher types straight into Moodle - section summaries, labels, warnings, passwords
# for shared folders - is not a file and not a link: it is inside the page. Labels render inline with
# no /mod/ link at all, which is why the enumerator never saw them (07/11/2026).
PAGE_TEXT_JS = r"""() => {
  // #page-content, not #region-main: on a course page the SUMMARY lives above the main region, so
  // reading #region-main kept the chrome ("Section outline / Collapse") and dropped the actual text
  // - the Estagio regulations were lost that way (07/11/2026).
  const r = document.querySelector('#page-content, #region-main, [role="main"]') || document.body;
  const hidden = [];
  // and none of the navigation furniture: the course index drawer, the block drawer, breadcrumbs
  r.querySelectorAll('[data-region="courseindex"], .courseindex, .drawer, #nav-drawer, nav, .breadcrumb')
    .forEach(n => { hidden.push([n, n.style.display]); n.style.display = 'none'; });
  const t = (r.innerText || '').replace(/\r/g, '').split('\n').map(l => l.trimEnd()).join('\n').replace(/\n{3,}/g, '\n\n').trim();
  hidden.forEach(([n, s]) => { n.style.display = s; });
  return t;
}"""

SUMMARY_JS = r"""() => {
  const s = document.querySelector('#course-summary, .course-summary, [data-region="course-summary"], .courseinfo .no-overflow');
  return s ? (s.innerText || '').replace(/\r/g, '').trim() : '';
}"""


def course_text(page, limit=40000):
    """The text of a COURSE page: the summary plus each section's own text.

    Not the whole #page-content: that container also holds the course-index drawer, and hiding it by
    selector failed on one theme ("Section outline / Collapse all" survived two attempts). Reading the
    sections cannot leak it, because the drawer is a sibling nav, never inside li.section (07/11/2026).
    """
    parts = []
    try:
        s = (page.evaluate(SUMMARY_JS) or "").strip()
    except Exception:
        s = ""
    if s:
        parts.append(s)
    try:
        for sec in page.evaluate(SECTIONS_JS, [OWN_HOSTS]) or []:
            t = (sec.get("text") or "").strip()
            if t and t not in parts:
                parts.append(t)
    except Exception:
        pass
    return "\n\n".join(parts)[:limit]


# modules whose page carries text worth keeping; a downloadable resource only has a button
TEXT_TYPES = ("page", "book", "label", "folder", "url", "assign", "quiz", "forum", "lesson",
              "feedback", "choice", "workshop", "glossary", "lti", "h5pactivity")


def page_text(page, limit=40000):
    """The visible text of the page's main region, collapsed. Empty string on any trouble."""
    try:
        return (page.evaluate(PAGE_TEXT_JS) or "")[:limit]
    except Exception:
        return ""


COURSE_LINKS_JS = r"""() => {
  // Boost puts an accessibility label inside the card link: <span class="sr-only">Course name</span>.
  // innerText includes it, so the first line became the UC name and the inventory gained a course
  // literally called "Course name" (smoke test, 28/11/2026). Drop those labels before reading, and
  // strip a leading label defensively for a theme that renders it some other way.
  const LABELS = ['course name', 'nome da disciplina', 'nome do curso'];
  const strip = (text) => {
    let out = String(text || '');
    for (const label of LABELS) {
      const lead = new RegExp('^\\s*' + label.replace(/[.*+?^${}()|[\]\\]/g, '\\$&') + '\\s*[:\\-–]?\\s*',
                              'i');
      out = out.replace(lead, '');
    }
    return out.trim();
  };
  const clean = (node) => {
    if (!node) return '';
    const clone = node.cloneNode(true);
    clone.querySelectorAll('.sr-only, .accesshide, .visually-hidden, [class*="sr-only"]')
         .forEach((el) => el.remove());
    return strip(clone.innerText || clone.textContent || '');
  };
  const out = [];
  document.querySelectorAll('a[href*="/course/view.php"]').forEach(a => {
    const href = a.href;
    let name = (clean(a) || a.getAttribute('title') || '').trim().split('\n')[0];
    if (!name) {
      const box = a.closest('li, .card, .coursebox, .course-card, .course-summaryitem, div[data-courseid]')
                  || a.parentElement;
      const h = box && box.querySelector('.coursename, .course-title, h3, h4');
      name = h ? clean(h).split('\n')[0] : '';
    }
    if (!name) {
      const m = /[?&]id=(\d+)/.exec(href);
      name = m ? ('course-' + m[1]) : '';
    }
    out.push({href: href, name: name.slice(0, 120)});
  });
  return out;
}"""


# The same label, for a name that arrives from somewhere this file cannot see (a cached
# moodle-courses.json written by an older build, a theme that renders the label as plain text).
# Kept beside COURSE_LINKS_JS so the two lists cannot drift.
NAME_LABELS = ("course name", "nome da disciplina", "nome do curso")


def clean_course_name(name: str) -> str:
    """Drop a leading accessibility label from a course name. Never returns a label as a name."""
    out = str(name or "").strip()
    for label in NAME_LABELS:
        if out.lower().startswith(label):
            out = out[len(label):].lstrip(" :-–—\t")
    return out.strip()

def harvest_file_urls(page):
    """Every pluginfile.php target on the page. Any element, not a theme's class names:
    a Moodle upgrade renames li.activity and the sync would silently find nothing."""
    try:
        return [u for u in (page.evaluate(HARVEST_JS) or []) if "pluginfile.php" in u]
    except Exception:
        return []


def course_sections(page):
    """[(section name, [module view urls])] for the course page we are on.

    Moodle 4's course index repeats every activity in a side drawer, so modules are deduped:
    without that the same file is fetched twice per course.
    """
    try:
        secs = page.evaluate(SECTIONS_JS, [OWN_HOSTS]) or []
    except Exception:
        secs = []
    out, seen = [], set()
    for s in secs:
        mods = []
        for m in s.get("mods") or []:
            if m not in seen:
                seen.add(m)
                mods.append(m)
        if mods:
            out.append((s.get("name") or "section", mods))
    if not out:                        # a theme without li.section: still sync the course
        try:
            mods = page.evaluate(MODS_JS) or []
        except Exception:
            mods = []
        out = [("course", mods)]
    return out


def folder_name(text, n=70):
    """A folder name from a Moodle course/section title. Rule lives in paths.sanitize_folder()."""
    return sanitize_folder(text, width=n)


# He ruled these out ("not worth saving", 07/11/2026): exam-browser installers and the Moodle copy of
# the user's own group delivery. Skipped at the URL, not after a 361 MB download - and not just
# dropped at
# filing time, or they come back on the next run.


def not_worth(url):
    raw = url or ""
    if SKIP_OWN_SUBMISSIONS and "/assignsubmission_file/" in raw:
        return "assignsubmission_file"
    name = unquote(raw.split("?")[0].rstrip("/").split("/")[-1])
    for p in NOT_WORTH_URL:
        if "/" in p:
            if p in raw:
                return p
        elif name.startswith(p):
            return p
    return ""


# one mark per action, so every line of the run reads the same
FLAGS = {"downloaded": "  + ", "revised": "  ~ ", "duplicate": "  = ", "already-saved": "  . ",
         "would-download": "  ? ", "unchanged": "  - ", "skipped": "  x ", "error": "  ! "}

# A HEAD through the page (not ctx.request, which cannot even verify the certificate): one small
# request per file instead of a full transfer, and it is the only way to tell "unchanged" from
# "the teacher replaced this file" without downloading the bytes again.
HEAD_JS = r"""async (u) => {
  try {
    const r = await fetch(u, {method: 'HEAD', credentials: 'include'});
    if (!r.ok) return {status: r.status};
    return {status: r.status,
            len: r.headers.get('content-length') || '',
            lm: r.headers.get('last-modified') || '',
            etag: r.headers.get('etag') || ''};
  } catch (e) { return {status: 0, error: String(e)}; }
}"""


def load_cache():
    try:
        return json.loads(CACHE_JSON.read_text(encoding="utf-8"))
    except Exception:
        return {}


def save_cache(cache):
    try:
        CACHE_JSON.parent.mkdir(parents=True, exist_ok=True)
        tmp = CACHE_JSON.with_suffix(".json.tmp")      # a /quit mid-write must not corrupt the cache
        tmp.write_text(json.dumps(cache, indent=1, ensure_ascii=False), encoding="utf-8")
        os.replace(tmp, CACHE_JSON)
    except Exception:
        pass


def clean_downloads(max_age_h=0.0, quiet=True):
    """Playwright writes every download to downloads_path and NEVER deletes it.

    One run left 83 MB of temp copies behind (45 files), on top of the staged ones - that is the
    "does it take space every time?" answer: it did, and now it does not (07/11/2026).
    max_age_h=0 clears everything (safe once the browser context is closed); a positive age keeps
    files a running or crashed session may still be writing.
    """
    if not DOWNLOADS.exists():
        return 0
    cutoff = time.time() - max_age_h * 3600
    freed = 0
    for entry in DOWNLOADS.iterdir():
        try:
            if entry.stat().st_mtime > cutoff:
                continue
            if entry.is_dir():
                size = sum(p.stat().st_size for p in entry.rglob("*") if p.is_file())
                shutil.rmtree(entry, ignore_errors=True)
            else:
                size = entry.stat().st_size
                entry.unlink()
            freed += size
        except OSError:
            continue
    if freed and not quiet:
        print(f"    freed {freed / 2**20:.0f} MB of browser download temp files")
    return freed


def same_file(known, meta):
    """True when the validators we actually got agree.

    Moodle serves pluginfile through PHP without a Content-Length (chunked), so requiring both
    Last-Modified and length meant "unchanged" could never match and every run re-downloaded
    everything (07/11/2026). Compare whatever both sides have; no validator at all = not the same.
    """
    checks = []
    for key in ("lm", "len", "etag"):
        a, b = known.get(key) or "", meta.get(key) or ""
        if a and b:
            checks.append(a == b)
    return bool(checks) and all(checks)


def head_of(page, url):
    try:
        return page.evaluate(HEAD_JS, url) or {}
    except Exception:
        return {}


# Actions that cost ONE network round trip. `skipped` (a URL rule, no request), `unchanged` (a
# HEAD that matched the cache) and `duplicate`/`already-saved` (an md5 we already hold) do not: the
# polite delay exists to be kind to Moodle between requests, and sleeping after a decision that
# made no request only made a re-run take as long as a first one (28/11/2026).
REQUEST_ACTIONS = ("downloaded", "revised", "would-download")


def sleep_between(action, delay):
    """Wait a polite jittered interval, only after an action that actually hit the network."""
    if delay and action in REQUEST_ACTIONS:
        time.sleep(float(delay) * random.uniform(0.8, 1.2))


DOWNLOAD_TIMEOUT_MS = 25000      # a link that never becomes a file must not stall the run


def fetch_via_browser(page, url, timeout_ms=None):
    """Download a file through the BROWSER, not the API request context.

    The site serves only its leaf certificate (no intermediate), so ctx.request.get refuses
    every file with "unable to verify the first certificate" - while the browser, which fetches the
    missing intermediate itself, accepts it. This route therefore gets the same trust decision the
    own clicks get, and no certificate checking is weakened to make it work (07/11/2026).

    Returns (Download, None) or (None, error). The Download is Playwright's to manage: never move or
    delete its temp file, use download.save_as() - moving it makes the NEXT download hang for the
    full timeout (that alternation, ok/timeout/ok/timeout, cost a debugging round).
    """
    timeout_ms = timeout_ms or DOWNLOAD_TIMEOUT_MS
    target = url
    if "forcedownload" not in target:
        target += ("&" if "?" in target else "?") + "forcedownload=1"
    if cancel_requested():
        raise Cancelled("cancelled before the download started")
    from ..watchdog import DownloadWatchdog, ProgressWatcher
    stalled = {"hit": False}

    def _snapshot_mtimes():
        snap = {}
        try:
            for p in DOWNLOADS.iterdir():
                if p.is_file():
                    snap[p] = p.stat().st_mtime_ns
        except OSError:
            pass
        return snap

    before_files = _snapshot_mtimes()

    def _active_download_path():
        newest_p, newest_t = "", 0
        try:
            for p in DOWNLOADS.iterdir():
                if not p.is_file():
                    continue
                mt = p.stat().st_mtime_ns
                if mt > before_files.get(p, 0) and mt >= newest_t:
                    newest_p, newest_t = str(p), mt
        except OSError:
            pass
        return newest_p

    def on_stall():
        # The only thing that unblocks a stalled transfer: take the browser down below it.
        stalled["hit"] = True
        from ..watchdog import kill_tree
        kill_tree(BROWSER_PIDS)

    watchdog = DownloadWatchdog(DOWNLOAD_TIMEOUT_MS / 1000.0, on_stall).start()
    progress_watcher = ProgressWatcher(_active_download_path, watchdog).start()
    try:
        with page.expect_download(timeout=timeout_ms) as dl:
            try:
                page.goto(target, wait_until="commit", timeout=timeout_ms)
            except Exception:
                pass          # a navigation that ends in a download always raises; that is fine
        download = dl.value
        failure = download.failure()
        if failure:
            # A cancel or a stall kill ends the transfer from underneath Playwright, and it reports
            # that as a download failure ("Target page, context or browser has been closed"). It is
            # the requested outcome, so it must not be filed as an error.
            if cancel_requested():
                raise Cancelled("cancelled during the download")
            if stalled["hit"]:
                return None, f"no progress for {DOWNLOAD_TIMEOUT_MS // 1000}s - transfer abandoned"
            return None, str(failure)[:160]
        return download, None
    except Exception as exc:
        # A cancel closes the context underneath us, which surfaces as a protocol/closed error.
        # That is the requested outcome, so it is not reported as a download failure.
        if cancel_requested():
            raise Cancelled("cancelled during the download") from exc
        if stalled["hit"]:
            return None, f"no progress for {DOWNLOAD_TIMEOUT_MS // 1000}s - transfer abandoned"
        return None, str(exc).splitlines()[0][:160]
    finally:
        progress_watcher.stop()
        watchdog.stop()


def looks_like_html(path):
    """A dead link or a WAF page arrives as an HTML file with a plausible name."""
    try:
        with open(path, "rb") as fh:
            head = fh.read(400).lstrip()[:200].lower()
    except OSError:
        return False
    return head.startswith(b"<!doctype html") or head.startswith(b"<html")


def _existing_in_class(where: dict, name: str) -> Path | None:
    """Locate an already-filed copy of `name` inside this course's class tree (including subfolders)."""
    class_dir = where.get("class_dir")
    if class_dir and (class_dir / name).exists():
        return class_dir / name
    seen = where.get("seen") or {}
    if not seen:
        return None
    class_root = class_dir.parent if class_dir else None
    for existing in seen.values():
        if not isinstance(existing, Path) or existing.name != name:
            continue
        if class_root is not None:
            try:
                existing.relative_to(class_root)
                return existing
            except ValueError:
                continue
        elif STAGING == existing or STAGING in existing.parents:
            continue
        else:
            return existing
    return None


def _store(download, url, where, dry, section):
    """File one finished Download into the staging tree. Returns the record."""
    rec = {"section": section, "url": (url or "").split("?")[0]}
    if cancel_requested():
        raise Cancelled("cancelled after the download finished")
    try:
        tmp = Path(download.path())
        if looks_like_html(tmp):
            rec.update(action="error", error="html page, not a file")
            return rec
        size = tmp.stat().st_size
        if not size:
            rec.update(action="error", error="empty file")
            return rec
        md5 = md5_file(tmp)
    except OSError as exc:
        rec.update(action="error", error=f"temp file: {exc}"[:160])
        return rec
    suggested = download.suggested_filename or ""
    name = safe_name(suggested or unquote((url or "").split("?")[0].rstrip("/").split("/")[-1]))
    rec.update(name=name, bytes=size, md5=md5)

    # Already held: in a class folder (the point of the whole exercise) or already staged and
    # waiting for filing. Either way it is not fetched again.
    hit = where["seen"].get(md5)
    if hit:
        inside_staging = STAGING == hit or STAGING in hit.parents
        rec.update(action="duplicate" if inside_staging else "already-saved", exists_as=rel(hit))
        return rec

    # Same name in the class folder (or any subfolder like materia/ or avaliacao/) with different
    # bytes = the teacher REVISED the deck. It is still new material, so it is staged, and the
    # record says which file it is a newer version of.
    existing_copy = _existing_in_class(where, name)
    if existing_copy and existing_copy.exists():
        try:
            differs = md5_file(existing_copy) != md5
        except OSError:
            differs = True
        if differs:
            rec["revised"] = name
            rec["supersedes"] = rel(existing_copy)

    dest_dir = where["dest"]
    target = dest_dir / name
    if target.exists():                      # same name twice in one pull, or two pulls before filing
        stem, ext = os.path.splitext(name)
        stamp = datetime.date.today().isoformat()
        target = dest_dir / f"{stem}__{stamp}{ext}"
        n = 2
        while target.exists():
            target = dest_dir / f"{stem}__{stamp}-{n}{ext}"
            n += 1
        rec["revised"] = name
    rec["dest"] = rel(target)
    if dry:
        rec["action"] = "would-download"
        return rec
    # Single-pass atomic copy + MD5 verification: stream Playwright's completed temp file into
    # `.part` while hashing on the fly (leaving Playwright's temp file untouched for its internal
    # bookkeeping), verify MD5 + size, then os.replace. Cuts disk I/O in half compared to save_as + re-hash.
    part = target.with_name(target.name + ".part")
    try:
        dest_dir.mkdir(parents=True, exist_ok=True)
        h_part = hashlib.md5()
        copied = 0
        with open(tmp, "rb") as src_fh, open(part, "wb") as dst_fh:
            for block in iter(lambda: src_fh.read(1 << 20), b""):
                if cancel_requested():
                    raise Cancelled("cancelled while saving")
                dst_fh.write(block)
                h_part.update(block)
                copied += len(block)
        if copied != size or h_part.hexdigest() != md5:
            raise OSError("md5 or size changed while saving")
        os.replace(part, target)
    except Cancelled:
        _discard(part)
        raise
    except Exception as exc:
        _discard(part)
        rec.update(action="error", error=f"save: {exc}"[:160])
        return rec
    where["seen"][md5] = target
    rec["action"] = "revised" if rec.get("revised") else "downloaded"
    return rec


def _discard(path):
    """Remove a .part file, ignoring the case where it was never created."""
    try:
        Path(path).unlink()
    except OSError:
        pass


def section_external_links(page):
    """Links sitting in a section's own summary/label, outside any module.

    "ETL Books / ETL Videos" shared by Drive link, with the folder password in the text beside it,
    is a section summary - no module, no file, so nothing else would ever see it (07/11/2026).
    """
    try:
        secs = page.evaluate(SECTIONS_JS, [OWN_HOSTS]) or []
    except Exception:
        return []
    out, seen = [], set()
    for s in secs:
        for link in s.get("links") or []:
            url = (link.get("url") or "").strip()
            if url and url not in seen:
                seen.add(url)
                out.append((s.get("name") or "section", url, (link.get("label") or "")[:90]))
    return out


def _emit_log(on_log, msg: str) -> None:
    print(msg)
    if on_log is not None:
        try:
            on_log(msg)
        except Exception:
            pass


def course_snapshot(page, limit=40000):
    """Single-evaluate course read: returns (sections, course_page_text, ext_links, mod_titles)."""
    try:
        secs = page.evaluate(SECTIONS_JS, [OWN_HOSTS]) or []
    except Exception:
        secs = []
    sections, seen_mods = [], set()
    mod_titles = {}
    parts = []
    try:
        s = (page.evaluate(SUMMARY_JS) or "").strip()
    except Exception:
        s = ""
    if s:
        parts.append(s)
    ext_links, seen_links = [], set()
    for sec in secs:
        mods = []
        for m in sec.get("mods") or []:
            if m not in seen_mods:
                seen_mods.add(m)
                mods.append(m)
        for m, title in (sec.get("mod_titles") or {}).items():
            if title and m not in mod_titles:
                mod_titles[m] = title
        if mods:
            sections.append((sec.get("name") or "section", mods))
        t = (sec.get("text") or "").strip()
        if t and t not in parts:
            parts.append(t)
        for link in sec.get("links") or []:
            url = (link.get("url") or "").strip()
            if url and url not in seen_links:
                seen_links.add(url)
                ext_links.append((sec.get("name") or "section", url, (link.get("label") or "")[:90]))
    if not sections:
        try:
            mods = page.evaluate(MODS_JS) or []
        except Exception:
            mods = []
        sections = [("course", mods)]
    return sections, "\n\n".join(parts)[:limit], ext_links, mod_titles


def grab(page, url, where, dry, section, label="", timeout_ms=None, cache=None, refresh=False,
         prefetched_meta=None):
    """Fetch one pluginfile URL into the staging tree. Returns a record, never raises.

    where = {"dest": the folder for this course+section,
             "seen": md5 -> path already held (class folders AND the staging tree),
             "class_dir": this course's classes/<UC>/moodle folder, or None}

    cache maps URL -> {md5, size, len, lm}. If the file's own validator (Last-Modified + length, both
    from a HEAD) is unchanged and we still hold that md5, nothing is downloaded - otherwise every run
    re-transferred every file just to find out it already had it (07/11/2026).
    """
    key = (url or "").split("#")[0]
    skip = not_worth(url)
    if skip:
        return {"section": section, "url": key, "action": "skipped",
                "name": unquote(url.split("?")[0].split("#")[0].rstrip("/").split("/")[-1]),
                "reason": "not worth keeping (installer / own upload)"}
    meta = prefetched_meta if prefetched_meta is not None else (
        head_of(page, url) if (cache is not None and not refresh) else {})
    if cache is not None and not refresh:
        known = cache.get(key) or {}
        held = where["seen"].get(known.get("md5") or "")
        if held and same_file(known, meta):
            return {"section": section, "url": key, "action": "unchanged",
                    "name": Path(held).name, "md5": known["md5"],
                    "bytes": known.get("size", 0), "dest": rel(held)}

    # Fast dry-run preview: classify uncached files from HEAD/RESOLVE headers without transferring
    # megabytes of file bodies. Actual sync still downloads & checks full MD5 for zero duplicates.
    if dry and meta and meta.get("status") == 200 and "text/html" not in (meta.get("ctype") or ""):
        cd = meta.get("cd") or ""
        m_utf8 = re.search(r"filename\*=UTF-8''([^;]+)", cd, re.I)
        m_plain = None if m_utf8 else re.search(r'filename="?([^";]+)"?', cd, re.I)
        if m_utf8:
            raw_name = unquote(m_utf8.group(1).strip())
        elif m_plain:
            cand = m_plain.group(1).strip()
            # Browser fetch() decodes HTTP header bytes as ISO-8859-1; Moodle often emits raw UTF-8
            # bytes inside filename="...", so recover UTF-8 cleanly when present.
            try:
                cand = cand.encode("latin-1").decode("utf-8")
            except (UnicodeEncodeError, UnicodeDecodeError):
                pass
            raw_name = unquote(cand)
        else:
            raw_name = unquote(key.split("?")[0].rstrip("/").split("/")[-1])
        name = safe_name(raw_name or "file")
        size = int(meta.get("len")) if str(meta.get("len") or "").isdigit() else 0
        existing_copy = _existing_in_class(where, name)
        if existing_copy and existing_copy.exists():
            try:
                existing_size = existing_copy.stat().st_size
            except OSError:
                existing_size = -1
            if size == 0 or existing_size == size:
                return {"section": section, "url": key, "action": "already-saved",
                        "name": name, "bytes": size or max(0, existing_size),
                        "exists_as": rel(existing_copy)}
            return {"section": section, "url": key, "action": "revised",
                    "name": name, "bytes": size, "revised": name,
                    "supersedes": rel(existing_copy)}
        rec = {"section": section, "url": key, "action": "would-download",
               "name": name, "bytes": size, "dest": rel(where["dest"] / name)}
        if label:
            rec["label"] = label[:90]
        return rec

    download, err = fetch_via_browser(page, url, timeout_ms)
    if not download:
        return {"section": section, "url": key, "action": "error", "error": f"download: {err}"}
    rec = _store(download, url, where, dry, section)
    if label:
        rec["label"] = label[:90]
    if cache is not None and rec.get("md5") and not dry:
        cache[key] = {"md5": rec["md5"], "size": rec.get("bytes", 0),
                      "len": meta.get("len", ""), "lm": meta.get("lm", ""),
                      "etag": meta.get("etag", "")}
    return rec


def store_download(download, url, where, dry, section):
    """File a download that the BROWSER started on its own.

    A 'resource' module often has no page at all: /mod/resource/view.php redirects straight to the
    file, so navigating to it raises "Download is starting" and the module used to be recorded as a
    page error while its file was never fetched - six real files lost that way (07/11/2026).
    """
    failure = download.failure()
    if failure:
        return {"section": section, "url": (url or "").split("?")[0],
                "action": "error", "error": f"download: {str(failure)[:120]}"}
    return _store(download, url, where, dry, section)


def sync_course(page, ctx, course, base, dry, only, manifest, delay=0.3, cache=None, refresh=False,
                base_seen=None, md5_cache=None, on_progress=None, on_log=None):
    """Pull one course into _INBOX/_MOODLE/<course>/<NN section>/. Nothing is filed from here:
    the class folders are only READ, to know what we already hold."""
    short = course.get("class") or guess_class(course["name"])
    if not wanted(course, only):
        return None
    folder = class_folder(course["name"])
    class_dir = (UNI / "classes" / folder / "moodle") if folder else None
    staged_course = STAGING / folder_name(course["name"])
    _emit_log(on_log, f"\n--- {course['name']}")
    _emit_log(on_log, f"    class {short or folder or '?'} | saved: {rel(class_dir) if class_dir else '-'}"
                      f" | new: {rel(staged_course)}")
    if not folder:
        _emit_log(on_log, "    ! no folder in classes/ for this UC - files stay in the inbox until one exists")
    entry = {"name": course["name"], "url": course["url"], "class": short, "folder": folder,
             "dest": rel(staged_course), "class_saved": rel(class_dir) if class_dir else "",
             "sections": [], "files": [], "links": [], "activities": [], "blind": []}
    resp = goto(page, course["url"])
    if not is_logged_in(page, resp):
        # the SAML session can die between courses. Without this check the login page read as a
        # course with zero modules (a green "nada novo") and its text overwrote 01-TEXTOS.md.
        _emit_log(on_log, "    ! the session ended before this course - nothing read, nothing written for it")
        entry["error"] = "session ended"
        manifest["courses"].append(entry)
        write_manifest(manifest)
        return entry
    try:      # the course format is server-rendered, but a JS-heavy format would read as empty
        page.wait_for_function(
            "() => document.querySelectorAll('li.section, [data-for=\"section\"], .course-section, "
            ".course-content ul.topics, .course-content ul.weeks, #region-main').length > 0",
            timeout=3000)
    except Exception:
        pass
    sections, course_page_text, ext_section_links, mod_titles = course_snapshot(page)
    total_mods = sum(len(m) for _, m in sections)
    _emit_log(on_log, f"    {len(sections)} section(s), {total_mods} module(s)")
    if on_progress is not None:
        on_progress(course["name"], 0, total_mods)
    module_texts = []
    # One index for the whole run: hashing the inbox, the project docs and estagio() once per course
    # was 10x the work, and a 2 GB file in the inbox made that 20 GB of reads (audit 09/11).
    seen = dict(base_seen or {})
    if folder:                      # the whole class tree: a deck saved in _source/ or pt/ counts
        seen.update(md5_index(UNI / "classes" / folder, cache=md5_cache))
    if base_seen is None:           # called on its own (tests, one-off): build what is missing
        seen.update(md5_index(STAGING, cache=md5_cache))
        for extra in _safe_extra_roots():
            seen.update(md5_index(extra, cache=md5_cache))
    entry["sections"] = [s for s, _ in sections]
    seen_mods, seen_links = set(), set()
    for sname, url_, label_ in ext_section_links:
        if url_ not in seen_links:
            seen_links.add(url_)
            entry["links"].append({"section": sname, "module": "(resumo da secção)",
                                   "type": "resumo", "label": label_, "url": url_})

    # Polite, WAF-safe chunked batching:
    # - Chunk into slices of 9 (exact multiple of concurrency=3 so there is zero pipeline bubble)
    #   to emit smooth progress ticks every ~2s and respond to Cancel immediately.
    # - Resource redirects & HTML modules: concurrency=3 with jittered pacing + 429/503 Retry-After
    #   exponential backoff and instant 403/WAF circuit breaker.
    # - Header-only pluginfile HEAD checks: concurrency=4 with half delay (tiny metadata responses).
    all_mods = [m for _, mods in sections for m in mods]
    delay_ms = int(max(0.0, float(delay or 0.0)) * 1000)
    chunk_size = 9
    fetched_count = 0
    resource_mods = [m for m in all_mods if "/mod/resource/" in m]
    resolved_map = {}
    for start in range(0, len(resource_mods), chunk_size):
        if cancel_requested():
            raise Cancelled("cancelled during course sync")
        chunk = resource_mods[start:start + chunk_size]
        try:
            part = page.evaluate(BATCH_RESOLVE_JS, [chunk, OWN_HOSTS, 3, delay_ms]) or {}
            resolved_map.update(part)
        except Exception:
            pass
        fetched_count += len(chunk)
        if on_progress is not None and total_mods > 0:
            on_progress(course["name"], min(fetched_count, max(0, total_mods - 1)), total_mods)
    non_res_mods = [m for m in all_mods if "/mod/resource/" not in m]
    fetched_mods = {}
    for start in range(0, len(non_res_mods), chunk_size):
        if cancel_requested():
            raise Cancelled("cancelled during course sync")
        chunk = non_res_mods[start:start + chunk_size]
        try:
            part = page.evaluate(FETCH_MOD_JS, [chunk, OWN_HOSTS, 3, delay_ms]) or {}
            fetched_mods.update(part)
        except Exception:
            pass
        fetched_count += len(chunk)
        if on_progress is not None and total_mods > 0:
            on_progress(course["name"], min(fetched_count, max(0, total_mods - 1)), total_mods)
    head_map = {}
    head_candidates = []
    for m in resource_mods:
        res = resolved_map.get(m) or {}
        t = (res.get("url") or "").split("#")[0]
        ct = res.get("ctype") or ""
        if t and ct and "text/html" not in ct and not not_worth(t):
            if res.get("lm") or res.get("len") or res.get("etag") or res.get("status") == 200:
                head_map[t] = {
                    "status": res.get("status", 200),
                    "ctype": ct,
                    "cd": res.get("cd") or "",
                    "len": res.get("len") or "",
                    "lm": res.get("lm") or "",
                    "etag": res.get("etag") or "",
                }
            elif cache is not None and not refresh:
                head_candidates.append(t)
        elif res.get("ok"):
            # HTML-wrapped /mod/resource/ parsed in the same fetch: promote into fetched_mods
            # and batch its pluginfile.php HEAD checks instead of falling back to page.goto().
            fetched_mods[m] = res
            if (cache is not None and not refresh) or dry:
                for u in res.get("files") or []:
                    clean_u = u.split("#")[0]
                    if not not_worth(clean_u) and clean_u not in head_map:
                        head_candidates.append(clean_u)
    if (cache is not None and not refresh) or dry:
        for m in non_res_mods:
            fm = fetched_mods.get(m) or {}
            for u in fm.get("files") or []:
                clean_u = u.split("#")[0]
                if not not_worth(clean_u) and clean_u not in head_map:
                    head_candidates.append(clean_u)
    if head_candidates:
        unique_heads = list(dict.fromkeys(head_candidates))
        head_delay_ms = int(delay_ms * 0.5)
        for start in range(0, len(unique_heads), 16):
            if cancel_requested():
                raise Cancelled("cancelled during course sync")
            try:
                extra_heads = page.evaluate(
                    BATCH_HEAD_JS, [unique_heads[start:start + 16], 4, head_delay_ms]
                ) or {}
                head_map.update(extra_heads)
            except Exception:
                pass

    done_mods = 0
    for i, (sname, mods) in enumerate(sections, 1):
        where = {"seen": seen, "class_dir": class_dir,
                 "dest": staged_course / f"{i:02d} {folder_name(sname)}"}
        for mod in mods:
            if cancel_requested():
                raise Cancelled("cancelled during course sync")
            if mod in seen_mods:
                continue
            seen_mods.add(mod)
            done_mods += 1
            if on_progress is not None:
                on_progress(course["name"], done_mods, total_mods)
            mtype = mod.split("/mod/")[1].split("/")[0] if "/mod/" in mod else "?"
            files_before = len(entry["files"])
            if mtype == "resource":
                res = resolved_map.get(mod)
                target, ctype = ((res.get("url") or ""), (res.get("ctype") or "")) if res else resolve_target(page, mod)
                if target and ctype and "text/html" not in ctype:
                    p_meta = head_map.get(target.split("#")[0]) if head_map else None
                    rec = grab(page, target, where, dry, sname, cache=cache, refresh=refresh,
                               prefetched_meta=p_meta)
                    rec["module_type"] = mtype
                    entry["files"].append(rec)
                    entry["activities"].append({"section": sname, "type": mtype,
                                                "title": rec.get("name") or url_name(target),
                                                "url": mod, "direct_download": True})
                    _emit_log(on_log, f"{FLAGS.get(rec['action'], '    ')}{rec['action']:14} "
                                      f"{str(rec.get('error') or rec.get('name') or target)[:78]}")
                    if not (dry and p_meta is not None):
                        sleep_between(rec["action"], delay)
                    continue
            fm = fetched_mods.get(mod)
            if fm and fm.get("ok"):
                # Title precedence, first match wins:
                #   1. the module's own heading (`fm["title"]`) - the name the teacher typed;
                #   2. the label of the link the module points at - a mod/url page often has NO
                #      heading, and its anchor text ("Deck on Slides") names the material better
                #      than the course-page chip does;
                #   3. the course-page chip label, which at least beats an empty cell.
                # The chip label used to sit at (1), which renamed every URL module after the chip
                # and made two different decks look like the same activity (06/12/2026).
                atitle = fm.get("title") or ""
                if mtype in TEXT_TYPES:
                    mt = fm.get("text") or ""
                    if mt.strip():
                        module_texts.append((sname, atitle or mtype, mtype, mt))
                ext = fm.get("ext") or []
                entry["activities"].append({
                    "section": sname, "type": mtype,
                    "title": (atitle or next((e.get("label") for e in ext if e.get("label")), "")
                              or mod_titles.get(mod, "")),
                    "url": mod})
                for e in ext:
                    u = e.get("url") or ""
                    if u and u not in seen_links:
                        seen_links.add(u)
                        entry["links"].append({"section": sname, "module": atitle, "type": mtype,
                                               "label": e.get("label", ""), "url": u})
                for u in fm.get("files") or []:
                    p_meta = head_map.get(u.split("#")[0]) if head_map else None
                    rec = grab(page, u, where, dry, sname, cache=cache, refresh=refresh,
                               prefetched_meta=p_meta)
                    entry["files"].append(rec)
                    flag = FLAGS.get(rec["action"], "    ")
                    detail = rec.get("error") or rec.get("name") or rec["url"]
                    if rec.get("revised"):
                        detail = f"{rec['revised']}  ->  {rec.get('name')}  (newer version)"
                    mb = rec.get("bytes", 0) / (1024 * 1024)
                    if mb >= 50:
                        detail = f"{detail}  [{mb:.0f} MB]"
                    _emit_log(on_log, f"{flag}{rec['action']:14} {str(detail)[:78]}")
                    if not (dry and p_meta is not None):
                        sleep_between(rec["action"], delay)
                continue
            started = []

            def _collect(dl):
                started.append(dl)

            page.on("download", _collect)
            nav_err = ""
            try:
                page.goto(mod, wait_until="domcontentloaded", timeout=45000)
            except Exception as exc:
                nav_err = str(exc).splitlines()[0]
            if nav_err and "Download is starting" in nav_err:
                for _ in range(40):          # the event lands a moment after the navigation fails
                    if started:
                        break
                    page.wait_for_timeout(100)
            try:
                page.remove_listener("download", _collect)
            except Exception:
                pass
            if started:
                mtype = mod.split("/mod/")[1].split("/")[0] if "/mod/" in mod else "?"
                rec = store_download(started[0], mod, where, dry, sname)
                rec["module_type"] = mtype
                entry["files"].append(rec)
                entry["activities"].append({"section": sname, "type": mtype,
                                            "title": rec.get("name", ""), "url": mod,
                                            "direct_download": True})
                flag = FLAGS.get(rec["action"], "    ")
                _emit_log(on_log, f"{flag}{rec['action']:14} {str(rec.get('error') or rec.get('name') or mod)[:78]}")
                sleep_between(rec["action"], delay)
                continue
            if nav_err:
                entry["files"].append({"section": sname, "url": mod, "action": "error",
                                       "error": f"page: {nav_err}"[:180]})
                continue
            mtype = mod.split("/mod/")[1].split("/")[0] if "/mod/" in mod else "?"
            # Same precedence as the batched path above: the module's own heading, then the label of
            # the link it points at, then the course-page chip. `document.title` carries the course
            # name, so an answer equal to the chip label is treated as "no heading", not a title.
            try:
                atitle = ((page.evaluate(ACTIVITY_JS) or {}).get("title", "") or "").strip()
                if atitle and mod_titles.get(mod) and atitle == mod_titles[mod]:
                    atitle = ""
            except Exception:
                atitle = ""
            if mtype in TEXT_TYPES:
                mt = page_text(page, 20000)
                if mt.strip():
                    module_texts.append((sname, atitle or mtype, mtype, mt))
            ext = []
            try:
                ext = page.evaluate(EXTERNAL_LINKS_JS, [OWN_HOSTS]) or []
            except Exception:
                ext = []
            if not atitle:
                atitle = next((e.get("label") for e in ext if e.get("label")), "") or mod_titles.get(mod, "")
            # a mod/url page often has no heading at all: the link's own label is its name
            entry["activities"].append({
                "section": sname, "type": mtype,
                "title": atitle or mod_titles.get(mod, "") or next((e.get("label") for e in ext if e.get("label")), ""),
                "url": mod})
            for e in ext:
                u = e.get("url") or ""
                if u and u not in seen_links:
                    seen_links.add(u)
                    entry["links"].append({"section": sname, "module": atitle, "type": mtype,
                                           "label": e.get("label", ""), "url": u})
            urls = harvest_file_urls(page)
            for u in urls:
                rec = grab(page, u, where, dry, sname, cache=cache, refresh=refresh)
                entry["files"].append(rec)
                flag = FLAGS.get(rec["action"], "    ")
                detail = rec.get("error") or rec.get("name") or rec["url"]
                if rec.get("revised"):
                    detail = f"{rec['revised']}  ->  {rec.get('name')}  (newer version)"
                mb = rec.get("bytes", 0) / (1024 * 1024)
                if mb >= 50:
                    detail = f"{detail}  [{mb:.0f} MB]"
                _emit_log(on_log, f"{flag}{rec['action']:14} {str(detail)[:78]}")
                sleep_between(rec["action"], delay)
            if mtype == "resource" and len(entry["files"]) == files_before:
                # a resource that yielded neither a file nor a readable page is a silent hole:
                # name it, or the next run misses it the same way and nobody notices (09/11/2026)
                entry["blind"].append({"section": sname, "url": mod})
                _emit_log(on_log, f"  ! {'resource':14} nothing behind {mod.rsplit('=', 1)[-1]} - check it by hand")
            time.sleep(delay)                 # a real page fetch: this one IS a network request
    entry["found"] = len(entry["files"])
    for key, action in (("downloaded", "downloaded"), ("revised", "revised"),
                        ("unchanged", "unchanged"), ("skipped", "skipped"),
                        ("duplicates", "duplicate"), ("already_saved", "already-saved")):
        entry[key] = sum(1 for f in entry["files"] if f.get("action") == action)
    entry["errors"] = sum(1 for f in entry["files"] if f.get("action") == "error")
    _emit_log(on_log, f"    -> {entry['found']} file(s): {entry['downloaded']} new, {entry['revised']} revised, "
                      f"{entry['already_saved']} already saved, {entry['duplicates']} already in inbox, "
                      f"{entry['unchanged']} unchanged, {entry['skipped']} skipped, {entry['errors']} error(s)")
    if entry["blind"]:
        _emit_log(on_log, f"    ! {len(entry['blind'])} resource(s) gave neither a file nor a page - see 'blind' "
                          f"in the manifest")
    manifest["courses"].append(entry)
    tdoc = write_text_doc(entry, staged_course, course_page_text, module_texts, dry)
    if tdoc:
        _emit_log(on_log, f"    texto: {len(course_page_text):,} chars da página + {len(module_texts)} módulo(s) "
                          f"-> {rel(tdoc)}")
    doc = write_links_doc(entry, staged_course, dry)
    if doc:
        _emit_log(on_log, f"    links: {len(entry['links'])} link(s), {len(entry['activities'])} atividade(s) "
                          f"-> {rel(doc)}")
    write_manifest(manifest)
    return entry


LINK_KINDS_DOC = ("url", "page", "book", "label", "lti", "forum", "quiz", "assign", "choice",
                  "feedback", "wiki", "glossary", "workshop", "lesson", "bigbluebuttonbn", "h5pactivity")


def write_text_doc(entry, staged_course, course_text, module_texts, dry):
    """01-TEXTOS.md: the text that never exists as a file.

    A section summary with the password for a shared folder, a label with the ETL reading list, the
    Estágio regulations pasted into the course page - none of it is a resource, a link or an
    activity, so without this it is lost the moment the session ends (07/11/2026).
    """
    if dry:
        return None
    if not (course_text or module_texts):
        return None
    lines = [f"# {entry['name']}", "",
             f"Texto extraído {datetime.datetime.now().isoformat(timespec='minutes')} - de {entry['url']}", ""]
    if course_text:
        lines += ["## Texto da página da UC (resumos de secção, etiquetas, avisos)", "",
                  course_text, ""]
    for sname, title, mtype, text in module_texts:
        lines += [f"## {title} [{mtype}] — {sname}", "", text, ""]
    try:
        staged_course.mkdir(parents=True, exist_ok=True)
        out = staged_course / "01-TEXTOS.md"
        out.write_text("\n".join(lines), encoding="utf-8")
        return out
    except OSError:
        return None


def activity_title(activity, course_name=""):
    """The name a teacher sees in Moodle, or the truth that we could not read it.

    On a quiz page ACTIVITY_JS reads `page-header-headings h1`, which carries the COURSE name when
    the module's own heading is rendered elsewhere - five IA quizzes all landed in the index as
    "Artificial Intelligence (ABC (DEG))" (09/11/2026), so a new quiz could not be told apart from
    an old one. An unread name is printed as such instead of being passed off as the title.
    """
    title = (activity.get("title") or "").strip()
    norm = lambda s: " ".join(s.lower().split())
    if not title:
        return "(sem título)"
    if course_name and norm(title) == norm(course_name):
        return "(nome não lido do Moodle)"
    return title


def clean_url(url: str) -> str:
    """A teacher's broken anchor can make one href swallow the next one.

    Moodle stores that href verbatim, so `a.href` comes back as
    `.../edit?usp=sharingCOURSE42%20Complex%20Search%2C%20https%3A%2F%2Fdocs.google.com%2F...`
    - a URL with a second http inside it, useless to click (found 18/11/2026).

    A Google Docs/Drive/Colab link is fully determined by its `/d/<ID>/`, so rebuild it from the
    ID and drop the garbage tail (a query string on those URLs is a view hint, not the document).
    Anything else is cut at the embedded `http` and loses the `%2C`/`%20`/comma-tail that the
    merge left behind. Single-source URLs come back unchanged, byte for byte.

    The v1 fix was written, tested, and then never took effect: a stale `__pycache__`/moodle_pull.pyc
    kept executing the pre-fix code, so `00-LINKS.md` still carried merged hrefs while every check
    looked green. Ported here so a link table is written from clean URLs, and pinned by a test.
    """
    u = (url or "").strip()
    cut = u.find("http", 1)
    if cut == -1:
        return u
    head = u[:cut]
    m = re.match(r"(https://(?:docs|drive|colab\.research)\.google\.com/(?:[\w-]+/)*d/[A-Za-z0-9_-]{20,})",
                 head)
    if m:
        return m.group(1)
    return head.rstrip("%2C%20, ")


def write_links_doc(entry, staged_course, dry):
    """00-LINKS.md inside the course folder: the material that is a LINK, not a file.

    Kept next to the downloads so it can be analysed later without a live session - that is the
    point, a Colab or a Slides deck leaves nothing on disk unless we write down where it is.
    """
    if dry:
        return None
    links = entry.get("links") or []
    acts = [a for a in (entry.get("activities") or []) if a.get("type") in LINK_KINDS_DOC]
    lines = [f"# {entry['name']}", "",
             f"Updated {datetime.datetime.now().isoformat(timespec='minutes')} - "
             f"from {entry['url']}", ""]
    if links:
        lines += ["## Material que está num LINK (não há ficheiro para descarregar)", "",
                  "| Aula | O que é | Tipo | Link |", "|---|---|---|---|"]
        for link in links:
            what = (link.get("module") or link.get("label") or link.get("type") or "").strip()
            lines.append(f"| {link.get('section', '')} | {what[:60]} | {link.get('type', '')} "
                         f"| {clean_url(link.get('url', ''))} |")
        lines.append("")
    if acts:
        lines += ["## Outras atividades da UC (sem ficheiros)", "",
                  "| Aula | Tipo | Título |", "|---|---|---|"]
        for a in acts:
            title = activity_title(a, entry.get("name"))
            url = (a.get("url") or "").strip()
            cell = f"[{title[:80]}]({url})" if url.startswith("http") else title[:80]
            lines.append(f"| {a.get('section', '')} | {a.get('type', '')} | {cell} |")
        lines.append("")
    if not links and not acts:
        return None
    try:
        staged_course.mkdir(parents=True, exist_ok=True)
        out = staged_course / "00-LINKS.md"
        out.write_text("\n".join(lines), encoding="utf-8")
        return out
    except OSError:
        return None


def write_manifest(manifest):
    totals = {k: sum(c.get(k, 0) for c in manifest["courses"])
              for k in ("found", "downloaded", "revised", "already_saved",
                        "duplicates", "errors")}
    totals["blind"] = sum(len(c.get("blind") or []) for c in manifest["courses"])
    manifest["totals"] = totals
    SYNC_JSON.parent.mkdir(parents=True, exist_ok=True)
    tmp = SYNC_JSON.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(manifest, indent=2, ensure_ascii=False), encoding="utf-8")
    os.replace(tmp, SYNC_JSON)


def save_course_inventory(courses):
    """Remember every UC the dashboard listed, even the ones this run did not select.

    The manifest only holds what the run touched, so without this a one-UC pull would shrink the
    app's chip list to that UC (09/11/2026).
    """
    try:
        old = {c.get("name"): c for c in json.loads(COURSES_JSON.read_text(encoding="utf-8"))}
    except Exception:
        old = {}
    rows = []
    for c in courses:
        prev = old.get(c["name"], {})
        rows.append({"name": c["name"], "url": c["url"], "class_short": guess_class(c["name"]),
                     "files": prev.get("files", 0), "sample": prev.get("sample", [])})
    try:
        COURSES_JSON.parent.mkdir(parents=True, exist_ok=True)
        COURSES_JSON.write_text(json.dumps(rows, indent=2, ensure_ascii=False), encoding="utf-8")
    except OSError:
        pass


def _seed_from_targets(targets, base_seen):
    """One course entry per target URL, from the manifest of the run that found it.

    The targeted path must not re-read a course page: the previous run already resolved each file's
    section, name and folder. This rebuilds the minimum `grab()` needs - `where["dest"]`, the md5
    index, the class folder - and reads the rest from what is on disk. A target the app knows by
    URL but that a previous run never recorded is fetched into the course's root folder rather than
    guessed into a section.
    """
    try:
        previous = json.loads(SYNC_JSON.read_text(encoding="utf-8"))
    except (OSError, ValueError, TypeError):
        previous = {}
    meta: dict[str, dict] = {}
    for course in (previous.get("courses") or []) if isinstance(previous, dict) else []:
        if not isinstance(course, dict) or not course.get("name"):
            continue
        for item in course.get("files") or []:
            if isinstance(item, dict) and item.get("url"):
                meta.setdefault(str(item["url"]),
                                {"course": course, "section": item.get("section") or ""})
    entries: dict[str, dict] = {}
    for url, hint in (targets or {}).items():
        hint = hint if isinstance(hint, dict) else {}
        known = meta.get(url) or {}
        source = known.get("course") or {}
        name = str(source.get("name") or hint.get("course") or "")
        if not name:
            continue
        entry = entries.get(name)
        if entry is None:
            folder = class_folder(name)
            staged_course = STAGING / folder_name(name)
            entry = {"name": name, "url": source.get("url") or hint.get("course_url") or "",
                     "class": source.get("class") or guess_class(name), "folder": folder,
                     "dest": rel(staged_course),
                     "class_saved": rel(UNI / "classes" / folder / "moodle") if folder else "",
                     "sections": [], "files": [], "links": [], "activities": [], "blind": [],
                     "_jobs": []}
            entries[name] = entry
        entry["_jobs"].append((url, known.get("section") or "", hint))
    for entry in entries.values():
        folder = entry["folder"]
        seen = dict(base_seen or {})
        if folder:
            seen.update(md5_index(UNI / "classes" / folder))
        staged_course = STAGING / folder_name(entry["name"])
        print(f"\n--- {entry['name']}")
        print(f"    class {entry['class'] or folder or '?'} | targeted: {len(entry['_jobs'])} item(s)")
        for url, section, hint in entry["_jobs"]:
            where = {"seen": dict(seen),
                     "class_dir": (UNI / "classes" / folder / "moodle") if folder else None,
                     "dest": (staged_course / folder_name(section)) if section else staged_course}
            entry["files"].append({"section": section, "url": url, "action": "pending",
                                   "name": hint.get("name") or url_name(url), "_where": where})
        entry.pop("_jobs", None)
    return list(entries.values())


def _sync_targets(page, target_entry, dry, cache, refresh, delay, on_progress=None, on_log=None):
    """Download exactly the files a preview named, and nothing else.

    No course page is read, no section is walked, no module is probed: each URL is already a
    pluginfile address that a previous run resolved. One failed target is recorded and the rest
    still run, which is `grab()`'s contract.
    """
    jobs = target_entry["files"]
    total = len(jobs)
    if on_progress is not None:
        on_progress(target_entry["name"], 0, total)
    for position, job in enumerate(jobs, 1):
        where = job.pop("_where", None)
        rec = grab(page, job["url"], where, dry, job["section"], cache=cache, refresh=refresh)
        rec.setdefault("module_type", "resource")
        job.update(rec)
        if on_progress is not None:
            on_progress(target_entry["name"], position, total)
        flag = FLAGS.get(rec["action"], "    ")
        detail = rec.get("error") or rec.get("name") or rec["url"]
        _emit_log(on_log, f"{flag}{rec['action']:14} {str(detail)[:78]}")
        if position < len(jobs) and rec["action"] in ("downloaded", "revised"):
            time.sleep(delay)                 # polite, and only between real transfers
    target_entry["found"] = len(jobs)
    for key, action in (("downloaded", "downloaded"), ("revised", "revised"),
                        ("unchanged", "unchanged"), ("skipped", "skipped"),
                        ("duplicates", "duplicate"), ("already_saved", "already-saved")):
        target_entry[key] = sum(1 for f in jobs if f.get("action") == action)
    target_entry["errors"] = sum(1 for f in jobs if f.get("action") == "error")
    _emit_log(on_log, f"    -> {target_entry['found']} file(s): {target_entry['downloaded']} new, "
                      f"{target_entry['revised']} revised, {target_entry['already_saved']} already saved, "
                      f"{target_entry['duplicates']} already in inbox, {target_entry['unchanged']} unchanged, "
                      f"{target_entry['skipped']} skipped, {target_entry['errors']} error(s)")
    return target_entry


def cmd_sync(sync_playwright, only=None, dry=False, delay=0.3, refresh=False, login_cb=None,
             non_interactive: bool = False, cookies=None, on_session=None, target_urls=None,
             on_progress=None, on_log=None):
    """Open the profile window, sign in if the SAML session is gone, then pull what we lack.

    `non_interactive` is what the desktop app passes: there is no console behind a `--windowed`
    build, so a prompt must never be reached. Without a session and without a `login_cb` the run
    closes the browser and returns 2, which the page already knows how to render.

    `cookies` are the in-RAM session cookies a previous login captured; `on_session` is called with
    the cookies of a run that ended signed in, so the app can hold them for the next one.

    `target_urls` is the fast path: a preview already resolved these exact files, so the run fetches
    THEM and returns. It discovers no courses and re-reads no course page - which is the difference
    between "one new file" costing one download and costing a second full crawl.
    """
    clean_downloads(2)                  # leftovers from a crashed run, never one still writing
    manifest = {"at": datetime.datetime.now().isoformat(timespec="seconds"),
                "dry_run": dry, "base": "", "courses": [], "totals": {}}
    cache = {} if refresh else load_cache()
    with sync_playwright() as p:
        # When the desktop app already holds live RAM session cookies (non_interactive=True), run
        # headless so no browser window flashes over the UI. Visible browser is used for interactive
        # CLI runs or when login_cb is expected to show the IdP page.
        headless_run = bool(non_interactive and cookies and not login_cb)
        ctx = open_context(p, headless=headless_run)
        try:
            if cookies:
                added = inject_cookies(ctx, cookies)
                print(f"  sessão: {added} cookie(s) restaurados da entrada anterior")
            page = ctx.pages[0] if ctx.pages else ctx.new_page()
            base = find_base(page, YEAR)
            manifest["base"] = base
            print(f"  base   : {base}")
            resp = goto(page, base + "/my/courses.php")
            if not is_logged_in(page, resp):
                if login_cb:
                    login_cb(page)              # the app fills the IdP form; the CLI waits for Enter
                    resp = goto(page, base + "/my/courses.php")
                else:
                    print("\nNot signed in. The window is on the IdP page - sign in there with your own")
                    print("account (no password is typed into anything I write, and none is stored).")
                    try:
                        interactive_or_exit(non_interactive=non_interactive, what="sync")
                    except NoConsole:
                        # No console to wait on. This is the designed refusal, not a failure: exit 2
                        # and let the app show its Entrar screen (28/11/2026).
                        print("  sem consola para esperar por ti: entra na janela e volta a tentar.")
                        return 2
                    input("\nWhen the course dashboard is showing, press Enter here... ")
                    resp = goto(page, base + "/my/courses.php")
                if not is_logged_in(page, resp):
                    print("  still not signed in - nothing was downloaded.")
                    return 2
            if on_session is not None:
                on_session(capture_cookies(ctx))
            md5_cache = _load_md5_cache()
            base_seen = md5_index(STAGING, cache=md5_cache)
            for extra in _safe_extra_roots():
                base_seen.update(md5_index(extra, cache=md5_cache))
            if target_urls:
                # FAST PATH. A preview already resolved these files, so this run reads no course
                # page and no module: it downloads exactly them. A full crawl to fetch one new
                # deck cost the user a second preview-length wait for one file (28/11/2026).
                entries = _seed_from_targets(target_urls, base_seen)
                if not entries:
                    _emit_log(on_log, "  nada de novo: nenhum alvo por descarregar")
                    manifest["cancelled"] = False
                    write_manifest(manifest)
                    return 0
                for entry in entries:
                    if cancel_requested():
                        manifest["cancelled"] = True
                        break
                    _sync_targets(page, entry, dry, cache, refresh, delay,
                                  on_progress=on_progress, on_log=on_log)
                    manifest["courses"].append(entry)
                    save_cache(cache)
                _save_md5_cache(md5_cache)
                write_manifest(manifest)
                t = manifest["totals"]
                print(f"\n=== {t.get('downloaded', 0)} new ({t.get('revised', 0)} revisions), "
                      f"{t.get('already_saved', 0)} already in a class folder, "
                      f"{t.get('errors', 0)} error(s) - {len(entries)} targeted course(s)")
                if manifest.get("cancelled"):
                    return 3
                freed = clean_downloads(0)
                if freed:
                    print(f"    freed {freed / 2**20:.0f} MB of browser temp files")
                return 1 if manifest["totals"].get("errors") else 0
            courses = all_course_links(page, base)
            if not courses:
                print("  ! no UC at all in that year folder - wrong academic year, or not enrolled yet")
                print(f"    (year used: {base}; force one with --year {academic_year()})")
                return 2
            print(f"  courses: {len(courses)}"
                  + (f" | selected: {sum(1 for c in courses if wanted(c, only))}" if only else ""))
            save_course_inventory(courses)
            for c in courses:
                print(f"    - {c['name'][:80]}" + ("" if wanted(c, only) else "   (not selected)"))
            cancelled = False
            for c in courses:
                if cancel_requested():
                    cancelled = True
                    break
                try:
                    sync_course(page, ctx, c, base, dry, only, manifest, delay, cache, refresh,
                                base_seen=base_seen, md5_cache=md5_cache,
                                on_progress=on_progress, on_log=on_log)
                    save_cache(cache)
                except Cancelled:
                    # A cancel is not a course failure: the run stops, the manifest keeps what it has.
                    cancelled = True
                    break
                except Exception as exc:
                    print(f"  ! {c['name'][:50]}: {str(exc).splitlines()[0][:120]}")
                    manifest["courses"].append({"name": c["name"], "url": c["url"],
                                                "class": guess_class(c["name"]),
                                                "files": [], "links": [], "error": str(exc)[:200]})
                    write_manifest(manifest)
            _save_md5_cache(md5_cache)
            manifest["cancelled"] = cancelled
            write_manifest(manifest)
            if cancelled:
                tmp = manifest["totals"]
                print(f"\n=== cancelado: {tmp.get('downloaded', 0)} new, {tmp.get('errors', 0)} error(s)")
                print("    nothing is half-written: a cancelled download leaves no .part and no record")
                return 3
            t = manifest["totals"]
            print(f"\n=== {t.get('downloaded', 0)} new in {rel(STAGING)} ({t.get('revised', 0)} of them "
                  f"revisions), {t.get('already_saved', 0)} already in a class folder, "
                  f"{t.get('duplicates', 0)} already in the inbox, {t.get('errors', 0)} error(s)")
            if t.get("blind"):
                print(f"    ! {t['blind']} resource(s) gave neither a file nor a page - the manifest "
                      f"lists them under 'blind'")
            print(f"    manifest: {rel(SYNC_JSON)}")
            if cache:
                print(f"    {len(cache)} file(s) remembered in {rel(CACHE_JSON)} - a rerun only")
                print("     revalidates them with a small HEAD request instead of downloading again")
            if t.get("downloaded"):
                print("    nothing was filed: ask Hermes to organise the inbox when you want it in the tree.")
            changed = [f for c in manifest["courses"] for f in c.get("files", [])
                       if f.get("action") == "revised"]
            if changed:
                print(f"\n  NEWER VERSION OF A DECK WE ALREADY HAD ({len(changed)}):")
                for f in changed:
                    print(f"    {f.get('supersedes') or f.get('revised')}")
                    print(f"      -> {f.get('dest')}   [{f.get('section')}]")
            if dry:
                print("    (dry run: nothing was written; uncached files classified from headers)")
            freed = clean_downloads(0)          # every download is saved to staging by now
            if freed:
                print(f"    freed {freed / 2**20:.0f} MB of browser temp files")
            return 1 if manifest["totals"].get("errors") else 0
        finally:
            close_context(ctx)


def cmd_inspect(sync_playwright):
    """Dump the pages the site really serves. Run this when a sync finds the wrong courses.

    Everything lands in .hermes/moodle-inspect/ - the real markup, so a selector is fixed from
    evidence instead of a guess (07/11/2026).
    """
    with sync_playwright() as p:
        ctx = open_context(p, headless=False)
        page = ctx.pages[0] if ctx.pages else ctx.new_page()
        base = find_base(page, YEAR)
        print(f"  base   : {base}")
        resp = goto(page, base + "/my/courses.php")
        if not is_logged_in(page, resp):
            print("\nNot signed in. Sign in in the window, then come back here.")
            # `inspect` is a diagnostic, so with no console it still dumps what the site served -
            # that is the evidence it exists for - instead of dying in input().
            if stdin_available():
                input("Press Enter when the dashboard is showing... ")
            else:
                print("  (no console: dumping the pages as they are)")
        print()
        for name, path in (("dashboard", "/my/courses.php"),
                           ("dashboard-all", "/my/courses.php?grouping=all"),
                           ("catalogue", "/course/index.php"),
                           ("frontpage", "/")):
            try:
                r = goto(page, base + path)
            except (SystemExit, Unreachable):
                print(f"  {path:30} unreachable")
                continue
            wait_courses(page)
            links = course_links(page)
            title = ""
            try:
                title = (page.title() or "")[:56]
            except Exception:
                pass
            print(f"  {path:30} {r.status if r else '?':>4}  {len(links):2} course link(s)  {title}")
            for c in links[:8]:
                print(f"        {c['name'][:62]:62} {c['url'].split('/')[-1][:26]}")
            dump(page, name)
        print(f"\n  dumps -> {rel(inspect_dir())}")
        close_context(ctx)
    return 0


def selftest():
    """The parts that must not be wrong: naming, dedupe, class mapping.

    Binds the shipped defaults first: v1's global constants are now derived from a config, so the
    checks below must run against the same values the app would use, without touching a real tree.
    """
    if not _configured:
        configure()
    # The shipped defaults deliberately carry NO routing codes, so the class-mapping checks below
    # bind a routing map of their own instead of assuming an institution's. That is also the proof
    # that the mapping is derived from config: nothing here knows a real course code.
    sample = dict(CLASSES)
    sample.update({"AAA": "Alpha Analysis", "BBB": "Beta Building"})
    CLASSES.clear()
    CLASSES.update(sample)
    try:
        return _selftest_checks()
    finally:
        CLASSES.clear()
        CLASSES.update({k: v for k, v in sample.items() if k not in ("AAA", "BBB")})


def _selftest_checks():
    from types import SimpleNamespace as NS

    assert safe_name('a/b:c*?"<>|.pdf') == "a b c.pdf"
    assert safe_name("ALG24_ConstraintSatisfaction.pdf") == "ALG24_ConstraintSatisfaction.pdf"
    assert safe_name("7 - Aula (26-27).pdf") == "7 - Aula (26-27).pdf"
    assert safe_name("CON.pdf") == "_CON.pdf"
    assert safe_name("") == "file"
    assert filename_of(NS(headers={"content-disposition": 'attachment; filename="x y.pdf"'}), "") == "x y.pdf"
    assert filename_of(NS(headers={"content-disposition": "attachment; filename*=UTF-8''Introdu%C3%A7%C3%A3o.pdf"}), "") == "Introdução.pdf"
    assert filename_of(NS(headers={}), "https://x/pluginfile.php/1/mod_folder/content/0/Deck%20A.pdf?forcedownload=1") == "Deck A.pdf"
    assert guess_class("AAA - Alpha Analysis - 26-27") == "AAA"
    assert guess_class("Beta Building 26-27") == "BBB"
    assert guess_class("Something else") == ""
    # a short code only matches as a WHOLE WORD: "ia" inside "licenciatura" once filed a degree
    # under the wrong UC (07/11/2026)
    assert guess_class("Undergraduate Programme in Example Studies") == ""
    # a new UC works without touching this file: the folder name is the course name minus the
    # trailing "(ABC (DEG))", and a course with no such folder is NOT invented a home
    assert class_folder("Alpha Analysis (ABC (DEG))") == CLASSES["AAA"]
    assert class_folder("Undergraduate Programme in Example Studies(ABC (DEG))") == ""
    # --only takes a code or any part of the name, accents and case ignored
    bbb_course = {"name": "Beta Building (ABC (DEG))"}
    assert wanted(bbb_course, ["bbb"])
    assert wanted(bbb_course, ["Beta"])
    assert wanted(bbb_course, ["beta building (abc (deg))"])
    assert not wanted(bbb_course, ["aaa"])
    assert not wanted(bbb_course, ["Alpha Analysis"])
    assert wanted(bbb_course, None)
    # a course link with no label is still a course, and the same href twice must collapse to one
    class FakePage:
        def __init__(self, raw):
            self.raw = raw

        def evaluate(self, js):
            return self.raw

    raw = [{"href": "https://e/course/view.php?id=11", "name": "course-11"},
           {"href": "https://e/course/view.php?id=11", "name": "ALG - Algorithms"},
           {"href": "https://e/course/view.php?id=12", "name": ""},
           {"href": "", "name": "no href"}]
    # The JS must reach the browser as JS. A double-escaped \\n or \\d is a silent no-op that
    # reads as "the selector does not work" two runs later.
    for js in (HARVEST_JS, RESOLVE_JS, SECTIONS_JS, MODS_JS, EXTERNAL_LINKS_JS, ACTIVITY_JS,
               COURSE_LINKS_JS, PAGE_TEXT_JS, SUMMARY_JS):
        assert "\\\\n" not in js and "\\\\d" not in js and "\\\\/" not in js, js[:70]
    # a JS literal that takes our own hosts must actually be called with them
    for js in (SECTIONS_JS, EXTERNAL_LINKS_JS):
        assert js.lstrip().startswith("([ownHosts])"), js[:40]
    assert "'\\n'" in COURSE_LINKS_JS and r"/[?&]id=(\d+)/" in COURSE_LINKS_JS

    links = course_links(FakePage(raw))
    assert len(links) == 2, links
    assert links[0]["name"] == "ALG - Algorithms", links[0]
    assert links[1]["url"].endswith("id=12"), links[1]

    # Boost's accessibility label must never become a course name (smoke test 28/11/2026). The JS
    # strips it in the page; this is the second line of defence, for a cached inventory written by
    # an older build and for a theme that renders the label as plain text.
    for raw_name, want in (("Course name", ""),
                           ("Course name ALG - Algorithms", "ALG - Algorithms"),
                           ("course name: ALG", "ALG"),
                           ("Nome da disciplina - NET", "NET"),
                           ("  Course name  ", ""),
                           ("ALG - Algorithms", "ALG - Algorithms")):
        assert clean_course_name(raw_name) == want, (raw_name, clean_course_name(raw_name))
        assert clean_course_name(raw_name).lower() not in NAME_LABELS or want == ""
    # and the list itself refuses a label as a name, falling back to course-<id>
    label_only = course_links(FakePage([{"href": "https://e/course/view.php?id=77",
                                         "name": "Course name"},
                                        {"href": "https://e/course/view.php?id=78",
                                         "name": "Nome da disciplina"}]))
    assert [c["name"] for c in label_only] == ["course-77", "course-78"], label_only
    assert not any(c["name"].lower() in NAME_LABELS for c in label_only), label_only

    # revalidation: Last-Modified alone is enough, because Moodle sends no Content-Length
    assert same_file({"lm": "a", "len": "", "etag": ""}, {"lm": "a", "len": ""})
    assert not same_file({"lm": "a", "len": "", "etag": ""}, {"lm": "b", "len": ""})
    assert same_file({"lm": "a", "len": "5", "etag": "x"}, {"lm": "a", "len": "5", "etag": "x"})
    assert not same_file({"lm": "a", "len": "5"}, {"lm": "a", "len": "6"})
    assert not same_file({"lm": "", "len": "", "etag": ""}, {"lm": "", "len": ""})

    # installers the user ruled out never touch the network - not even a page evaluate
    class _Boom:
        def evaluate(self, *a, **k):
            raise AssertionError("a skipped file must not touch the page")

    # The patterns come from config, so the checks bind their own: the shipped list is empty by
    # design, and a URL rule must still be decided from the URL alone.
    global NOT_WORTH_URL
    NOT_WORTH_URL = ("SEB_", "SafeExamBrowser-")
    try:
        assert not_worth("https://x/pluginfile.php/1/mod_resource/content/0/SEB_3.10.2.920.zip?a=1")
        assert not_worth("https://x/pluginfile.php/1/mod_resource/content/0/SafeExamBrowser-3.7.1.zip")
        assert not not_worth("https://x/pluginfile.php/1/mod_resource/content/0/Alpha_ML.pdf")
        assert grab(_Boom(), "https://x/pluginfile.php/1/mod_resource/content/0/SEB_x.zip",
                    {}, False, "s")["action"] == "skipped"
    finally:
        NOT_WORTH_URL = ()

    import tempfile
    with tempfile.TemporaryDirectory() as td:
        root = Path(td)
        (root / "a").mkdir()
        (root / "a" / "one.pdf").write_bytes(b"same")
        (root / "two.txt").write_bytes(b"other")
        idx = md5_index(root)
        assert idx[hashlib.md5(b"same").hexdigest()].name == "one.pdf", idx
        assert len(idx) == 2
        assert md5_index(root / "missing") == {}
    # host safety: derived, not literal. A foreign host is never navigation, a sub-domain is ours.
    assert host_allowed(f"{MOODLE}/course/view.php?id=2")
    assert host_allowed("https://" + (IDP_HOSTS[0] if IDP_HOSTS else "idp.invalid") + "/login")
    assert not host_allowed(f"https://{IDP_HOSTS[0] if IDP_HOSTS else 'idp'}.evil.example/login")
    assert not host_allowed("https://example.invalid/file.zip")
    assert _host_in("https://idp.example.pt/x", "idp.example.pt")
    assert not _host_in("https://x.evil.com/x", "evil.com.evil") and not _host_in("https://a.b/x", "")
    assert _year_in(f"{MOODLE}/2627/course/view.php?id=3") == "2627"
    assert _year_in("https://elsewhere.invalid/2627/") == ""

    # The GUI bug that shipped: `input()` in a `--windowed` build. A stream of None (what Python
    # actually gives that build) and a pipe (what a script gives it) must both read as "nobody is
    # there", and asking anyway must be a NoConsole, never a RuntimeError from input().
    class _Pipe:
        def isatty(self):
            return False

    assert stdin_available(None) is False
    assert stdin_available(_Pipe()) is False
    for _ in range(2):
        try:
            interactive_or_exit(non_interactive=True, what="sync")
        except NoConsole:
            pass
        else:
            raise AssertionError("a non-interactive run must not be allowed to prompt")
    saved_stdin = sys.stdin
    try:
        sys.stdin = _Pipe()
        try:
            interactive_or_exit(non_interactive=False, what="sync")
        except NoConsole:
            pass
        else:
            raise AssertionError("no tty must read as non-interactive")
    finally:
        sys.stdin = saved_stdin

    # Session cookies: captured for OUR hosts only, and never for a host that is not ours.
    class _Ctx:
        def __init__(self, cookies):
            self._cookies = cookies
            self.added = []

        def cookies(self):
            return self._cookies

        def add_cookies(self, items):
            self.added.extend(items)

        def clear_cookies(self):
            self.added.clear()

    ours = (urlsplit(MOODLE).hostname or "base.invalid")
    idp = IDP_HOSTS[0] if IDP_HOSTS else "idp.invalid"
    captured = capture_cookies(_Ctx([
        {"name": "MoodleSession", "value": "abc", "domain": ours, "path": "/", "httpOnly": True},
        {"name": "idp_sso", "value": "xyz", "domain": "." + idp, "path": "/"},
        {"name": "tracker", "value": "nope", "domain": "ads.evil.example", "path": "/"},
        {"name": "", "value": "nameless", "domain": ours, "path": "/"},
        "not-a-dict",
    ]))
    assert [c["name"] for c in captured] == ["MoodleSession", "idp_sso"], captured
    assert all("evil" not in c["domain"] for c in captured), captured
    back = _Ctx([])
    assert inject_cookies(back, captured) == 2
    assert inject_cookies(back, [{"name": "x", "value": "y", "domain": "evil.example"}]) == 0
    assert inject_cookies(back, []) == 0 and inject_cookies(back, None) == 0
    clear_session(back)
    assert back.added == []

    # path safety: every component inside a root, and nothing escapes it
    import tempfile as _tf
    with _tf.TemporaryDirectory() as td:
        base = Path(td)
        assert safe_join(base, "a", "b.pdf") == (base / "a" / "b.pdf").resolve()
        for evil in ("../outside.pdf", "..\\outside.pdf", "a/../../x", "..."):
            got = safe_join(base, evil)
            assert got == base or got.is_relative_to(base.resolve()), (evil, got)
        # an absolute-looking component is flattened to one harmless name INSIDE the root
        flat = safe_join(base, "/etc/passwd")
        assert flat.parent == base.resolve() and "etc" not in flat.name.replace("_etc_", ""), flat
        assert flat.is_relative_to(base.resolve())
        try:
            (base / "link").symlink_to(base.parent)
        except (OSError, NotImplementedError):
            pass  # Windows without Developer Mode / elevation cannot create symlinks
        else:
            try:
                safe_join(base, "link", "escaped.txt")
                raise AssertionError("a symlink out of the root must be refused")
            except PathEscape:
                pass
    assert sanitize_name("NUL.txt").startswith("_")
    assert len(sanitize_name("a" * 400 + ".pdf").split(".")[0]) == 150

    print("selftest: all checks OK")
    return 0
