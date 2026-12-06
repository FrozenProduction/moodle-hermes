"""The JS bridge: every method a page may call, and nothing else.

    api = Api()                       # binds config, paths, logging
    webview.create_window(..., js_api=api)

WHY IT LOOKS LIKE THIS
    pywebview exposes every public method of the object it is handed as `window.pywebview.api`.
    That surface is the app's entire attack surface from the page side, so it is deliberately
    small, typed, and enumerated:

      * NO generic `run`, `exec`, `eval`, `read_file`, `open_path`, or free-form URL argument.
        A page cannot name a program, a command, a URL, or an arbitrary path.
      * Arguments are validated against an allow-list of shapes before anything is touched. A
        string that is not an enum member is refused, not sanitised into something valid.
      * `open_folder` takes one of three ENUM values and resolves the real directory inside a
        configured root; the path never comes from JS.
      * Nothing returns a cookie, a token, a password, or a URL with a credential in it.

RETURN SHAPE, EVERY METHOD
    success  {"ok": true,  ...payload}
    failure  {"ok": false, "error": {"code": <E_*>, "message": <PT-PT, user-facing>, "detail"?: str}}

    The message is European Portuguese because the page shows it verbatim; `detail` is a short
    technical string for the log drawer and never contains a secret.

THREADING
    pywebview calls a bridge method on its own thread, and Playwright's sync API is thread-affine:
    the browser run must live on ONE thread for its whole life. So `sync` and `preview` hand work to
    a single long-lived worker thread, and the page polls `poll()` for progress. `cancel` is the
    only method that reaches into a live run, and it only sets a flag plus the Phase 1 kill path.
"""
from __future__ import annotations

import datetime
import json
import webbrowser
import os
import threading
import time
import traceback
from pathlib import Path
from typing import Any, Callable
from urllib.parse import urlsplit

from .. import config as cfg_mod
from .. import logging_setup
from ..paths import AppDirs, PathEscape, UniPaths, app_dirs, safe_join
from ..engine import filing, pull

# The three folders the page may ask to open, and the only three.
OPEN_TARGETS = ("inbox", "classes", "logs", "root")

# Error codes. Each one maps to a designed state in the UI, so the copy is chosen by the page.
E_BAD_ARGS = "E_BAD_ARGS"
E_OUTSIDE_ROOT = "E_OUTSIDE_ROOT"
E_NO_BROWSER = "E_NO_BROWSER"
E_NO_ROOT = "E_NO_ROOT"
E_SESSION = "E_SESSION"
E_BUSY = "E_BUSY"
E_OFFLINE = "E_OFFLINE"
E_LAYOUT = "E_LAYOUT"
E_FAILED = "E_FAILED"

# run phases the page renders
PHASE_IDLE = "idle"
PHASE_PREVIEW = "preview"
PHASE_SYNCING = "syncing"
PHASE_DONE = "done"
PHASE_ERROR = "error"
PHASE_CANCELLED = "cancelled"

MAX_LOG_LINES = 2000
MAX_COURSE_IDS = 200
LOGIN_TIMEOUT_S = 300.0       # five minutes to type a password is generous; a window that waits
                              # forever is a hung app

# Exit code 2 from the engine means "no session", as distinct from "no course at all". The page
# needs to tell those two apart: one is `view-session-expired`, the other is a plain message.
ENGINE_NO_SESSION = "sem-sessao"
ENGINE_NO_COURSES = "sem-ucs"


# What a manifest action means to the page. An action that is not here is not a row.
# `would-download` only ever comes from a dry run; the rest come from a real one.
_ACTION_KIND = {
    "would-download": "new", "downloaded": "new", "revised": "revised",
    "unchanged": "unchanged", "already-saved": "unchanged", "duplicate": "unchanged",
    "skipped": "skipped",
}


def _manifest_rows(manifest: Any) -> tuple[list[dict], dict[str, int], dict[str, dict]]:
    """(rows, counts, targets) for the step-3 table, read from a manifest - dry or real.

    ONE parser for both paths, deliberately. A preview and a sync write the same file with the same
    actions, so the page must not learn two slightly different readings of it: the counts on the
    Pronto card and the rows underneath have to agree, whichever button produced them.
    """
    rows: list[dict] = []
    counts = {"new": 0, "revised": 0, "unchanged": 0, "skipped": 0, "blind": 0}
    targets: dict[str, dict] = {}
    courses = manifest.get("courses") if isinstance(manifest, dict) else None
    for course in courses or []:
        if not isinstance(course, dict):
            continue
        cname = str(course.get("name", ""))
        for item in course.get("files") or []:
            if not isinstance(item, dict):
                continue
            action = item.get("action", "")
            kind = _ACTION_KIND.get(action)
            if kind is None:
                continue
            counts[kind] += 1
            if kind in ("new", "revised") and item.get("url"):
                # The URL a download will actually hit, resolved by the dry run already.
                url = str(item["url"])
                targets.setdefault(url, {"course": cname,
                                         "course_url": course.get("url") or "",
                                         "name": item.get("name") or ""})
            if kind == "unchanged":
                continue                    # 84 unchanged rows would bury the 11 that matter
            rows.append({"course": cname, "section": item.get("section", ""),
                         "name": item.get("name") or item.get("url", ""), "kind": kind,
                         "action": action, "size": int(item.get("bytes") or 0)})
        for blind in course.get("blind") or []:
            if not isinstance(blind, dict):
                blind = {}
            counts["blind"] += 1
            rows.append({"course": cname, "section": blind.get("section", ""),
                         "name": blind.get("url", ""), "kind": "blind",
                         "action": "blind", "size": 0})
    counts["total"] = counts["new"] + counts["revised"]
    return rows, counts, targets


def _manifest_totals(manifest: Any) -> dict[str, int]:
    """The three numbers the Pronto card prints: what landed, what changed, what was already held.

    `totals` is written by the engine at the end of a run, and is the best source when it is there.
    When it is not (an interrupted run's partial manifest, or a hand-written one), the per-course
    counters give the same numbers; when THOSE are absent too, the file records themselves are
    counted. Never a zero just because the summary block is missing.
    """
    data = manifest if isinstance(manifest, dict) else {}
    summary = data.get("totals")
    summary = summary if isinstance(summary, dict) else {}
    courses = [c for c in (data.get("courses") or []) if isinstance(c, dict)]

    def per_course(key: str, actions: tuple[str, ...]) -> int:
        total = 0
        for course in courses:
            if isinstance(course.get(key), int) and not isinstance(course.get(key), bool):
                total += int(course[key])
                continue
            total += sum(1 for f in course.get("files") or []
                         if isinstance(f, dict) and f.get("action") in actions)
        return total

    def total(key: str, *actions: str) -> int:
        if isinstance(summary.get(key), int) and not isinstance(summary.get(key), bool):
            return int(summary[key])
        return per_course(key, actions)

    return {"new": total("downloaded", "downloaded"),
            "revised": total("revised", "revised"),
            "unchanged": total("unchanged", "unchanged")
            + total("already_saved", "already-saved")
            + total("duplicates", "duplicate")}


def _ok(**payload) -> dict:
    return {"ok": True, **payload}


def _err(code: str, message: str, detail: str = "") -> dict:
    out: dict[str, Any] = {"ok": False, "error": {"code": code, "message": message}}
    if detail:
        out["error"]["detail"] = detail[:400]
    return out


def _on_idp(url: str) -> bool:
    """True when `url` is on an identity provider. That page is the sign-in FORM, never a session."""
    host = (urlsplit(url or "").hostname or "").lower()
    if not host:
        return False
    for idp in pull.IDP_HOSTS:
        known = (idp or "").lower().lstrip(".")
        if known and (host == known or host.endswith("." + known)):
            return True
    return False


def _session_page_ok(page, resp=None) -> bool:
    """The login loop's one question: is the page the user is LOOKING AT a signed-in Moodle page?

    Three refusals run before the engine is asked, because each has read as "signed in" at some
    point: a page outside our hosts, the IdP's own form, and Moodle's `/login/`. Only then does
    `pull.is_logged_in` look for a logout link or a course link.
    """
    try:
        if page.is_closed():
            return False                 # a closed page is not a session, whatever it last showed
        url = page.url or ""
    except Exception:
        return False                     # any exception reading a dead page is "not a session"
    if not pull.host_allowed(url) or "/login/" in url or _on_idp(url):
        return False
    return bool(pull.is_logged_in(page, resp))


class Api:
    """The bridge. One instance for the life of the window.

    `runner` exists so a test can drive a run without a browser: it defaults to the real engine
    call and is replaced with a fake in `tests/test_api.py`.
    """

    # Documents the surface for a reader and for the test that asserts it never grows a generic verb.
    METHODS = ("get_state", "save_settings", "pick_folder", "login", "sign_out", "list_courses",
               "preview", "sync", "cancel", "poll", "open_folder", "report", "window_action",
               "quit")
    WINDOW_ACTIONS = ("minimize", "toggle_maximize", "drag_start", "resize_start")
    RESIZE_EDGES = ("n", "s", "e", "w", "ne", "nw", "se", "sw")

    # -- WHAT PYTHON MUST NOT SEE, AND WHY IT IS NOT PARANOIA ------------------------------------
    # pywebview's `util.generate_js_object` walks `dir(js_api)` and RECURSES into every public
    # attribute that is a non-callable object with a `__module__` - which is every `Path`, every
    # `AppDirs`, every config dict. Measured against this class before the fix below: 378
    # entries reached the page, including `dirs.config.read_text`, `.write_text`, `.unlink`,
    # `.mkdir`, `.glob`, `.rename` and `uni_root.parent.parent...`. That is a complete filesystem
    # API inside the window, which would have made the whole `open_folder` allow-list pointless.
    #
    # The fix is two-layered, because one layer is a library's behaviour and the other is ours:
    #   1. every attribute that is not a bridge method is private (`_dirs`, `_cfg`, `_uni_root`),
    #      and pywebview skips names starting with `_` before it looks at them;
    #   2. `_serializable = False` on this class makes pywebview skip the whole object if its
    #      internals are ever cleared again - `getattr(attr, "_serializable", True)` in its code.
    # tests/test_api.py asserts the exposure through a faithful copy of pywebview's own walker,
    # so a regression fails a test instead of shipping.
    _serializable = False

    def __init__(self, *, dirs: AppDirs | None = None, cfg: dict | None = None,
                 uni_root: Path | str | None = None,
                 runner: Callable[..., Any] | None = None,
                 confirm: Callable[[str], bool] | None = None,
                 window: Any = None) -> None:
        self._dirs = dirs or app_dirs()
        self._notice: str | None = None
        self._cfg, self._notice = cfg_mod.load(self._dirs.config_file) if cfg is None else (cfg, None)
        self._log = logging_setup.setup(self._dirs.logs) if logging_setup else None

        # Root resolution: explicit argument, then --uni-dir/MOODLE_UNI, then the default profile.
        resolved, self._root_why = cfg_mod.resolve_uni_root(self._cfg, str(uni_root) if uni_root else None)
        self._uni_root: Path | None = resolved

        self._runner = runner or self._default_runner
        self._confirm = confirm
        self._window = window
        self._maximized = False

        # Run state, guarded by one lock. The page polls it; the worker writes it.
        self._lock = threading.RLock()
        self._thread: threading.Thread | None = None
        self._log_lines: list[str] = []
        self._log_cursor = 0
        # `run` also carries what the last sync used, so the page can say "N itens" honestly.
        self._run: dict[str, Any] = {"id": 0, "running": False, "phase": PHASE_IDLE,
                                     "done": 0, "total": 0, "course": "", "cancelled": False,
                                     "targets": 0, "mode": ""}
        self._progress: dict[str, dict[str, int]] = {}
        self._preview: dict[str, Any] | None = None
        # WHAT A PREVIEW RESOLVED, KEPT FOR THE SYNC THAT FOLLOWS IT.
        #
        # `preview()` is a dry run: it walks every selected course and learns exactly which files are
        # new or revised. Then `sync()` used to walk every course AGAIN, to discover the same list
        # and download one file. Two full crawls for one deck (28/11/2026).
        #
        # So the preview records its targets here, tagged with the selection it was produced for.
        # A sync for the same selection uses them: nothing to fetch ends immediately, N items fetch
        # exactly N. The record is dropped when the run finishes, when the selection changes, and on
        # any error - a stale target list is worse than a slow crawl.
        self._preview_targets: dict[str, Any] | None = None
        self._last_run: dict[str, Any] | None = None
        # "unknown" until something observes the profile: a fresh app has no evidence either way,
        # and a gate on an unobserved "signed_out" would refuse the very first sync.
        self._session: dict[str, Any] = {"state": "unknown", "expires": None}
        # THE SESSION, IN RAM ONLY.
        #
        # Moodle's MoodleSession and the IdP's session cookies are SESSION cookies: Chromium keeps
        # them in memory, so `ctx.close()` at the end of the login window destroys them. The next
        # headless run then found an empty jar, bounced to the IdP, and the app said "sessão
        # terminada" one second after a successful Entrar (28/11/2026).
        #
        # This list is the fix, and its rules are absolute:
        #   * never written to disk (no config key, no log line, no report);
        #   * never returned by get_state / poll / report - it is a private attribute;
        #   * emptied by sign_out() and quit();
        #   * host-filtered by pull.capture_cookies/inject_cookies on the way in AND out.
        self._session_cookies: list[dict] = []

    # -- binding -------------------------------------------------------------------------------
    def _bind_engine(self) -> Path | None:
        """Bind pull/filing to the current config and root. None when no root is usable."""
        root = self._uni_root
        if root is None:
            return None
        pull.configure(cfg=self._cfg, uni_root=root, profile=self._dirs.profile)
        filing.configure(cfg=self._cfg, uni_root=root)
        return root

    def _default_runner(self, **kwargs):
        """The real run. Kept in one place so a test can substitute it wholesale."""
        from playwright.sync_api import sync_playwright

        return pull.cmd_sync(sync_playwright, **kwargs)

    # -- state ---------------------------------------------------------------------------------
    def get_state(self) -> dict:
        """Everything the page needs to draw itself once, then it polls for changes."""
        with self._lock:
            run = dict(self._run)
            cursor = self._log_cursor
            preview = self._preview
            last = self._last_run
        root = self._uni_root
        browser = self._browser_info()
        return _ok(
            notice=self._notice,
            profile=self._profile_view(),
            profiles=self._profiles_view(),
            session=self._session_view(),
            browser=browser,
            root={"path": str(root) if root else "", "exists": bool(root and Path(root).is_dir()),
                  "why": self._root_why},
            courses=self._courses_view(),
            run=run,
            preview=preview,
            last_run=last,
            legacy_profiles=self._legacy_view(),
            log={"lines": self._log_tail(cursor), "cursor": cursor},
            settings=self._settings_view(),
            version=self._version(),
        )

    def _version(self) -> str:
        from .. import __version__
        return __version__

    def _profile_view(self) -> dict:
        for profile in self._cfg.get("profiles") or []:
            if isinstance(profile, dict) and profile.get("default"):
                return {"name": profile.get("name", ""), "uni_root": profile.get("uni_root", "")}
        return {"name": "", "uni_root": ""}

    def _profiles_view(self) -> list[dict]:
        out = []
        for profile in self._cfg.get("profiles") or []:
            if not isinstance(profile, dict):
                continue
            out.append({"name": profile.get("name", ""), "uni_root": profile.get("uni_root", ""),
                        "default": bool(profile.get("default"))})
        return out

    def _session_view(self) -> dict:
        """Session freshness. Derived from the profile's cookie jar, never from a stored secret."""
        with self._lock:
            return dict(self._session)

    def _browser_info(self) -> dict:
        browser_cfg = self._cfg.get("browser") or {}
        name, exe = pull.found_browser(browser_cfg.get("preferred", "auto"),
                                       browser_cfg.get("executable"))
        tried = pull.browser_candidates(browser_cfg.get("preferred", "auto"),
                                        browser_cfg.get("executable"))
        # `label` is what the page prints. `name` stays the enum the settings compare against, so
        # capitalisation can never break `preferred: "brave"` (smoke test: "edge encontrado").
        return {"found": bool(name), "name": name, "label": pull.browser_label(name),
                "path": exe, "tried": tried[:6]}

    def _courses_view(self) -> list[dict]:
        """The course inventory, with a new-item count computed from the last run's manifest."""
        new_counts = self._new_counts()
        rows: list[dict] = []
        if self._uni_root is None:
            return rows
        try:
            data = json.loads(UniPaths(self._uni_root).courses_json.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            data = []
        for course in data if isinstance(data, list) else []:
            if not isinstance(course, dict) or not course.get("name"):
                continue
            name = str(course["name"])
            rows.append({"id": name, "name": name, "label": pull.strip_parens(name)[:60],
                         "class": course.get("class_short") or pull.guess_class(name),
                         "new": int(new_counts.get(name, 0))})
        return rows

    def _new_counts(self) -> dict[str, int]:
        """How many files the last run brought for each course, from the manifest on disk."""
        counts: dict[str, int] = {}
        if self._uni_root is None:
            return counts
        try:
            manifest = json.loads(UniPaths(self._uni_root).sync_json.read_text(encoding="utf-8"))
        except (OSError, ValueError, TypeError):
            return counts
        for course in (manifest.get("courses") or []) if isinstance(manifest, dict) else []:
            if not isinstance(course, dict):
                continue
            fresh = sum(1 for f in course.get("files") or []
                        if isinstance(f, dict) and f.get("action") in ("downloaded", "revised"))
            if fresh:
                counts[str(course.get("name", ""))] = fresh
        return counts

    def _legacy_view(self) -> list[dict]:
        """v1's in-tree browser profiles, shown so the user can be offered their removal."""
        if not self._uni_root:
            return []
        try:
            from ..browser import legacy_profiles
            return [{"path": str(path), "bytes": size}
                    for path, size in legacy_profiles(Path(self._uni_root))]
        except Exception:
            return []

    def _settings_view(self) -> dict:
        """A copy of the config with nothing secret in it - there is nothing secret to strip."""
        return {
            "routing": dict(self._cfg.get("routing") or {}),
            "year": self._cfg.get("year", "auto"),
            "browser": dict(self._cfg.get("browser") or {}),
            "sync": {k: v for k, v in (self._cfg.get("sync") or {}).items()
                     if k in ("delay_s", "auto_file", "skip_own_submissions", "skip_url_patterns")},
            "moodle": {"base_url": (self._cfg.get("moodle") or {}).get("base_url", "")},
        }

    # -- settings ------------------------------------------------------------------------------
    def save_settings(self, payload: Any = None) -> dict:
        """Validate and persist the settings the page edited. Unknown keys are refused, not stored."""
        if not isinstance(payload, dict):
            return _err(E_BAD_ARGS, "As definições têm de ser um objeto.")
        candidate = json.loads(json.dumps(self._cfg))          # deep copy, no shared lists
        warnings: list[str] = []

        if "routing" in payload:
            routing = payload["routing"]
            if not isinstance(routing, dict) or not all(
                    isinstance(k, str) and isinstance(v, str) for k, v in routing.items()):
                return _err(E_BAD_ARGS, "O encaminhamento tem de ligar um código a uma pasta.")
            candidate["routing"] = {k.strip(): v.strip() for k, v in routing.items() if k.strip()}

        if "year" in payload:
            year = payload["year"]
            if not (year == "auto" or (isinstance(year, str) and year.isdigit() and len(year) == 4)):
                return _err(E_BAD_ARGS, "O ano letivo é \"auto\" ou quatro dígitos, por exemplo 2627.")
            candidate["year"] = year

        if "browser" in payload:
            browser = payload["browser"]
            if not isinstance(browser, dict):
                return _err(E_BAD_ARGS, "O browser tem de ser um objeto.")
            for key in ("preferred", "session_mode", "executable"):
                if key not in browser:
                    continue
                if key == "executable":
                    value = browser[key]
                    if value not in (None, "") and not isinstance(value, str):
                        return _err(E_BAD_ARGS, "O caminho do browser tem de ser texto ou nulo.")
                    candidate["browser"]["executable"] = value or None
                elif key == "preferred":
                    if browser[key] not in cfg_mod.ENUMS["browser.preferred"]:
                        return _err(E_BAD_ARGS, "Browser desconhecido.")
                    candidate["browser"]["preferred"] = browser[key]
                else:
                    if browser[key] not in cfg_mod.ENUMS["browser.session_mode"]:
                        return _err(E_BAD_ARGS, "Modo de sessão desconhecido.")
                    candidate["browser"]["session_mode"] = browser[key]

        if "sync" in payload:
            sync = payload["sync"]
            if not isinstance(sync, dict):
                return _err(E_BAD_ARGS, "A sincronização tem de ser um objeto.")
            if "delay_s" in sync:
                delay = sync["delay_s"]
                if isinstance(delay, bool) or not isinstance(delay, (int, float)) \
                        or not 0 <= float(delay) <= 10:
                    return _err(E_BAD_ARGS, "O atraso tem de estar entre 0 e 10 segundos.")
                candidate["sync"]["delay_s"] = float(delay)
            if "auto_file" in sync:
                if not isinstance(sync["auto_file"], bool):
                    return _err(E_BAD_ARGS, "Arrumar nas UCs tem de ser verdadeiro ou falso.")
                candidate["sync"]["auto_file"] = sync["auto_file"]
            if "skip_own_submissions" in sync:
                if not isinstance(sync["skip_own_submissions"], bool):
                    return _err(E_BAD_ARGS, "Ignorar as minhas entregas tem de ser verdadeiro ou falso.")
                candidate["sync"]["skip_own_submissions"] = sync["skip_own_submissions"]
            if "skip_url_patterns" in sync:
                patterns = sync["skip_url_patterns"]
                if not isinstance(patterns, list) or not all(isinstance(p, str) for p in patterns):
                    return _err(E_BAD_ARGS, "Os padrões a ignorar têm de ser uma lista de texto.")
                candidate["sync"]["skip_url_patterns"] = [p for p in patterns if p.strip()]

        if "profiles" in payload:
            profiles = payload["profiles"]
            if not isinstance(profiles, list):
                return _err(E_BAD_ARGS, "Os perfis têm de ser uma lista.")
            cleaned = []
            for i, profile in enumerate(profiles):
                if not isinstance(profile, dict):
                    return _err(E_BAD_ARGS, f"Perfil {i + 1} inválido.")
                name = profile.get("name")
                root = profile.get("uni_root")
                if not isinstance(name, str) or not name.strip():
                    return _err(E_BAD_ARGS, f"Perfil {i + 1} precisa de um nome.")
                if not isinstance(root, str) or not Path(root).is_absolute():
                    return _err(E_BAD_ARGS, f"Perfil {i + 1} precisa de uma pasta absoluta.")
                cleaned.append({"name": name.strip(), "uni_root": root,
                                "default": bool(profile.get("default"))})
            if not any(p["default"] for p in cleaned):
                return _err(E_BAD_ARGS, "Um dos perfis tem de ser o predefinido.")
            if sum(1 for p in cleaned if p["default"]) > 1:
                return _err(E_BAD_ARGS, "Só um perfil pode ser o predefinido.")
            candidate["profiles"] = cleaned

        if "moodle" in payload:
            moodle = payload["moodle"]
            if not isinstance(moodle, dict) or not isinstance(moodle.get("base_url"), str):
                return _err(E_BAD_ARGS, "O endereço do Moodle tem de ser texto.")
            url = moodle["base_url"].strip().rstrip("/")
            if not url.startswith("https://") or " " in url:
                return _err(E_BAD_ARGS, "O endereço do Moodle tem de começar por https://")
            candidate["moodle"]["base_url"] = url

        try:
            cfg_mod.save(self._dirs.config_file, candidate)
        except cfg_mod.ConfigError as exc:
            return _err(E_BAD_ARGS, "Estas definições não são válidas.", str(exc))
        except OSError as exc:
            return _err(E_FAILED, "Não consegui guardar a configuração.", str(exc))

        self._cfg = candidate
        resolved, self._root_why = cfg_mod.resolve_uni_root(self._cfg, None)
        if resolved is not None:
            self._uni_root = resolved
        self._bind_engine()
        return _ok(warnings=warnings)

    # -- folder picker -------------------------------------------------------------------------
    def pick_folder(self, payload: Any = None) -> dict:
        """Open the native folder picker and return the chosen path. JS cannot supply a path."""
        kind = (payload or {}).get("kind", "uni_root") if isinstance(payload, dict) else "uni_root"
        if kind not in ("uni_root",):
            return _err(E_BAD_ARGS, "Escolha de pasta desconhecida.")
        try:
            import webview

            window = self._window or (webview.windows[0] if webview.windows else None)
            if window is None:
                return _err(E_FAILED, "A janela não está pronta.")
            chosen = window.create_file_dialog(webview.FOLDER_DIALOG)
        except Exception as exc:                       # a headless test, or no pywebview at all
            return _err(E_FAILED, "Não consegui abrir o seletor de pastas.", str(exc))
        path = (chosen or [None])[0] if isinstance(chosen, (list, tuple)) else chosen
        if not path:
            return _ok(path=None)
        root = Path(str(path))
        if not root.is_dir():
            return _err(E_BAD_ARGS, "Essa pasta não existe.")
        return _ok(path=str(root))

    # -- session -------------------------------------------------------------------------------
    def login(self) -> dict:
        """Open a visible browser on the app profile and WAIT for the user to finish in it.

        `pull.cmd_login` ends with `input()` because the CLI has a console to prompt on; a bridge
        call has none. So the app drives the same engine steps itself and decides "signed in" from
        the page, not from a keypress: the user signs in in the real window, and the moment Moodle
        reports a valid session the worker closes the browser and returns.
        """
        if self._uni_root is None:
            return _err(E_NO_ROOT, "Escolhe primeiro a pasta do uni.")
        if self._busy():
            return _err(E_BUSY, "Já há uma sincronização a correr.")
        browser = self._browser_info()
        if not browser["found"]:
            return self._no_browser()
        self._bind_engine()

        def work():
            from playwright.sync_api import sync_playwright
            return self._login_worker(sync_playwright)

        self._start_worker("login", work)
        return _ok(run_id=self._run["id"], session=self._session_view())

    def _login_worker(self, sync_playwright) -> int:
        """Visible window: navigate ONCE, then watch until the profile is signed in.

        The polling loop must never navigate. `goto` inside it re-loaded `/my/` every 1.5 s, which
        bounced the window back to the IdP on every tick and threw away whatever the user was
        typing: on the first real Windows smoke test the login page could not be completed at all
        (28/11/2026). One navigation, then read only.

        On success it captures the context's cookies into RAM (`_session_cookies`) BEFORE closing,
        because a session cookie does not survive the close.
        """
        deadline = time.monotonic() + LOGIN_TIMEOUT_S
        with sync_playwright() as p:
            ctx = pull.open_context(p, headless=False)
            try:
                page = ctx.pages[0] if ctx.pages else ctx.new_page()
                self._append_log("browser aberto: entra com a tua conta na janela")
                base = pull.find_base(page, pull.YEAR)
                try:
                    resp = pull.goto(page, base + "/my/")
                except pull.Unreachable as exc:
                    self._append_log(f"sem rede: {exc}")
                    return 3
                # The profile may already carry a session: say so before the loop waits at all.
                if _session_page_ok(page, resp):
                    self._keep_session(ctx)
                    self._set_session("ok", None)
                    self._append_log("sessão válida")
                    return 0
                while time.monotonic() < deadline:
                    if pull.cancel_requested():
                        raise pull.Cancelled("login cancelado")
                    if page.is_closed():
                        self._set_session("signed_out", None)
                        self._append_log("janela de login fechada")
                        return 2
                    if _session_page_ok(page):
                        self._keep_session(ctx)
                        self._set_session("ok", None)
                        self._append_log("sessão válida")
                        return 0
                    try:
                        page.wait_for_timeout(1500)
                    except Exception:
                        continue          # a page closed mid-wait: is_closed() decides next tick
                self._set_session("signed_out", None)
                self._append_log("a sessão não ficou válida a tempo")
                return 2
            finally:
                try:
                    ctx.close()
                except Exception:
                    pass

    def _keep_session(self, ctx) -> None:
        """Hold the live context's cookies in RAM. Called only when the page proved a session."""
        cookies = pull.capture_cookies(ctx)
        with self._lock:
            self._session_cookies = cookies
        self._append_log(f"sessão guardada em memória: {len(cookies)} cookie(s)")

    def _drop_session(self) -> None:
        """Forget the session, and every cookie that proved it."""
        with self._lock:
            self._session_cookies = []
        self._set_session("signed_out", None)

    def sign_out(self) -> dict:
        """Wipe the whole browser profile. This is the only method that deletes anything."""
        if self._busy():
            return _err(E_BUSY, "Para a sincronização antes de terminar a sessão.")
        try:
            from ..browser import wipe_profile
            wiped = wipe_profile(self._dirs.profile)
        except Exception as exc:
            return _err(E_FAILED, "Não consegui apagar o perfil do browser.", str(exc))
        # The cookies that proved the session go with it: leaving them in RAM would make the next
        # run believe it is still signed in after the user asked to stop.
        self._drop_session()
        self._append_log("sessão terminada: o perfil do browser foi apagado")
        return _ok(wiped=wiped)

    # -- courses -------------------------------------------------------------------------------
    def list_courses(self, payload: Any = None) -> dict:
        """Ask Moodle for the course list. Read-only: it downloads nothing."""
        if self._uni_root is None:
            return _err(E_NO_ROOT, "Escolhe primeiro a pasta do uni.")
        if self._busy():
            return _err(E_BUSY, "Já há uma sincronização a correr.")
        browser = self._browser_info()
        if not browser["found"]:
            return self._no_browser()
        refresh = bool((payload or {}).get("refresh", False)) if isinstance(payload, dict) else False
        self._bind_engine()

        def work():
            from playwright.sync_api import sync_playwright
            # `non_interactive=True`: there is no console behind this window. A run that needs a
            # person to press Enter must return 2 (the page then shows Entrar), never call input().
            return pull.cmd_courses(sync_playwright, non_interactive=True,
                                    cookies=self._cookies())

        self._start_worker("courses", work)
        return _ok(run_id=self._run["id"], refresh=refresh)

    # -- preview -------------------------------------------------------------------------------
    def preview(self, payload: Any = None) -> dict:
        """A dry run: the engine still fetches every file to compare md5, but writes nothing."""
        ids = self._course_ids(payload)
        if isinstance(ids, dict):
            return ids                                     # already an error object
        if self._uni_root is None:
            return _err(E_NO_ROOT, "Escolhe primeiro a pasta do uni.")
        if self._busy():
            return _err(E_BUSY, "Já há uma sincronização a correr.")
        browser = self._browser_info()
        if not browser["found"]:
            return self._no_browser()
        self._bind_engine()
        error = self._require_session()
        if error:
            return error

        def work():
            # The real engine call. `preview` is a dry sync, so it takes the same contract: no
            # console, the in-RAM cookies, and a callback that refreshes them when it succeeds.
            code = self._run_engine(only=ids or None, dry=True,
                                    delay=float((self._cfg.get("sync") or {}).get("delay_s", 0.3)),
                                    refresh=False)
            if code in (0, 1):
                self._collect_preview(ids)
            return code

        self._start_worker(PHASE_PREVIEW, work)
        return _ok(run_id=self._run["id"])

    def _cookies(self) -> list[dict]:
        """A copy of the in-RAM session, for handing to a run. Never leaves this process."""
        with self._lock:
            return [dict(c) for c in self._session_cookies]

    def _run_engine(self, **kwargs) -> int:
        """Call the engine with the session contract every run shares.

        One place, so no call site can forget `non_interactive` (which crashed a `--windowed` build
        with `RuntimeError: lost sys.stdin`) or the cookies (without which the run after Entrar
        bounced to the IdP). `_runner` stays the injectable seam the tests replace; every runner,
        real or fake, receives the same kwargs.
        """
        kwargs.setdefault("non_interactive", True)
        kwargs["cookies"] = self._cookies()
        kwargs["on_session"] = self._remember
        kwargs.setdefault("on_progress", self._on_progress)
        kwargs.setdefault("on_log", self._append_log)
        return self._runner(**kwargs)

    def _on_progress(self, course: str, done: int, total: int) -> None:
        with self._lock:
            self._progress[str(course)] = {"done": int(done), "total": int(total)}

    def _remember(self, cookies) -> None:
        """The engine reports the cookies of a run that ended signed in; hold them for next time."""
        if cookies:
            with self._lock:
                self._session_cookies = [dict(c) for c in cookies]
            self._append_log(f"sessão renovada em memória: {len(cookies)} cookie(s)")

    def _read_manifest(self) -> Any:
        """The manifest on disk, or None when there is not one to read."""
        if self._uni_root is None:
            return None
        try:
            return json.loads(UniPaths(self._uni_root).sync_json.read_text(encoding="utf-8"))
        except (OSError, ValueError, TypeError):
            return None

    def _collect_preview(self, course_ids: list[str] | None = None) -> None:
        """Turn the manifest the dry run just wrote into the table step 3 renders, and keep the
        exact URLs it found as new/revised for the sync that may follow."""
        manifest = self._read_manifest()
        if manifest is None:
            # No manifest: nothing was learned. `total` is included so the primary button reads
            # `total > 0` as false rather than `undefined > 0`.
            self._set_preview({"rows": [], "counts": {"new": 0, "revised": 0, "total": 0,
                                                     "unchanged": 0, "skipped": 0, "blind": 0}})
            return
        rows, counts, targets = _manifest_rows(manifest)
        self._set_preview({"rows": rows[:500], "counts": counts})
        with self._lock:
            self._preview_targets = {"course_ids": sorted(course_ids or []), "targets": targets,
                                     "counts": counts,
                                     "at": datetime.datetime.now().isoformat(timespec="seconds")}

    def _collect_sync(self) -> dict[str, int]:
        """Repaint step 3 from the manifest a DIRECT sync just wrote, and return its totals.

        Why this exists (28/11/2026): pressing `Sincronizar` without a `Pré-visualizar` first did
        download the files, but the page kept saying `0 novos · 0 revistos · 0 já tinhas` and the
        table stayed empty - because only `preview()` ever read the manifest back. The numbers were
        on disk and nowhere else. So a finished real run reads its own manifest too, and the rows
        are what ACTUALLY happened: `downloaded`/`revised` files and the `blind` resources that
        yielded neither a file nor a page. Nothing is repainted as "still to come": the run is over.
        """
        manifest = self._read_manifest()
        if manifest is None:
            return _manifest_totals(None)
        rows, counts, _ = _manifest_rows(manifest)
        totals = _manifest_totals(manifest)
        # Only what the run DID: files that landed, files a teacher revised, and the resources
        # that yielded neither a file nor a page. A `skipped` row is a URL rule that never asked
        # for anything, and an `unchanged` one is already on disk - neither is news after a run.
        # The strip still reports the true `unchanged`, never new+revised folded into it: summing
        # them printed "igual 3" over a table of 2 written files (28/11/2026).
        done = [row for row in rows if row.get("kind") in ("new", "revised", "blind")]
        self._set_preview({"rows": done[:500],
                           "counts": {"new": totals["new"], "revised": totals["revised"],
                                      "total": totals["new"] + totals["revised"],
                                      "unchanged": totals["unchanged"],
                                      "skipped": counts.get("skipped", 0),
                                      "blind": counts.get("blind", 0)}})
        return totals

    def _targets_for(self, ids: list[str]) -> tuple[str, dict[str, Any] | None]:
        """The preview's target list, if it was produced for exactly this selection.

        ("", targets) when it can be used, ("why", None) when it cannot - and the caller then takes
        the full crawl, which is always correct, just slower. Guessing here would be worse than a
        slow run: a target list from another selection would download the wrong UCs.
        """
        with self._lock:
            cached = self._preview_targets
        if not cached:
            return "no preview", None
        if tuple(cached.get("course_ids") or ()) != tuple(sorted(ids or [])):
            return "selection changed", None
        total = int((cached.get("counts") or {}).get("total") or 0)
        return "", {"targets": dict(cached.get("targets") or {}), "total": total}

    # -- sync ----------------------------------------------------------------------------------
    def sync(self, payload: Any = None) -> dict:
        """Start a real run on the worker thread. Refuses when one is already live."""
        ids = self._course_ids(payload)
        if isinstance(ids, dict):
            return ids
        if self._uni_root is None:
            return _err(E_NO_ROOT, "Escolhe primeiro a pasta do uni.")
        if self._busy():
            return _err(E_BUSY, "Já há uma sincronização a correr.")
        browser = self._browser_info()
        if not browser["found"]:
            return self._no_browser()
        self._bind_engine()
        error = self._require_session()
        if error:
            return error
        auto_file = bool((payload or {}).get("auto_file", False)) if isinstance(payload, dict) else False

        # THE FAST PATH, DECIDED BEFORE THE WORKER STARTS so the page can see it in `run.mode`.
        #
        # A preview for this same selection already resolved every new/revised file. If it found
        # none, there is nothing to crawl for and the run must not open a browser at all; if it
        # found N, the run fetches exactly those N. Without a usable preview the run is a full
        # crawl, which is what the very first sync has to be.
        why, cached = self._targets_for(ids)
        targets = cached["targets"] if cached else None
        total = cached["total"] if cached else None
        if cached is not None and not targets:
            # Nothing new: answer immediately, with no browser and no Moodle request. The counters
            # come from the preview so the "done" card has real numbers, not zeros.
            counts = dict((self._preview or {}).get("counts") or {})
            self._finish_without_crawl(ids, counts)
            return _ok(run_id=self._run["id"], targets=0, mode="cached")

        def work():
            if targets is not None:
                self._append_log(f"sync direto: {total} item(ns) da pré-visualização, "
                                 f"sem reler as UCs")
            code = self._run_engine(only=ids or None, dry=False,
                                    delay=float((self._cfg.get("sync") or {}).get("delay_s", 0.3)),
                                    refresh=False, target_urls=targets)
            if code in (0, 1):
                with self._lock:
                    self._preview_targets = None       # spent: the next sync must preview again
            if auto_file and code == 0 and not pull.cancel_requested():
                self._append_log("a arrumar nas UCs…")
                self._set_phase(PHASE_SYNCING, course="")
                filing.configure(cfg=self._cfg, uni_root=self._uni_root)
                filing.main([])
                self._append_log("arrumação concluída")
            return code

        def collect(code: int) -> dict:
            """Read the run's own manifest back, so Pronto and step 3 show what just happened."""
            totals = self._collect_sync()
            self._append_log(f"resultado: {totals['new']} novo(s), {totals['revised']} revisto(s), "
                             f"{totals['unchanged']} já tinha")
            return {"totals": totals}

        self._start_worker(PHASE_SYNCING, work, collect=collect, targets=total or 0,
                           mode="targeted" if targets is not None else "full")
        return _ok(run_id=self._run["id"], targets=total, mode="targeted" if targets is not None
                   else "full", preview_reason=why)

    def _finish_without_crawl(self, ids: list[str], counts: dict) -> None:
        """Complete a sync the preview already answered: nothing new, nothing to fetch.

        It still goes through the normal run state, so the page renders it exactly like any other
        finished run - a "done" card with the real zero - rather than a special case the UI would
        have to know about.
        """
        self._append_log("nada de novo: a pré-visualização não encontrou ficheiros novos")
        with self._lock:
            self._run = {"id": self._run["id"] + 1, "running": False, "phase": PHASE_DONE,
                         "done": 0, "total": 0, "course": "", "cancelled": False,
                         "error": "", "started": datetime.datetime.now().isoformat(timespec="seconds")}
            self._progress = {}
            self._last_run = {"id": self._run["id"], "phase": PHASE_DONE,
                              "at": self._run["started"], "detail": "", "reason": "",
                              "totals": {"new": int(counts.get("new") or 0),
                                         "revised": int(counts.get("revised") or 0),
                                         "unchanged": int(counts.get("unchanged") or 0)},
                              "targeted": 0}
            self._preview_targets = None
        # The run's own counters are what the page reads after a sync; keep them honest.
        self._set_preview_after_sync(counts)

    def _set_preview_after_sync(self, counts: dict) -> None:
        """Repaint the step-3 table as "all of it is in the inbox" once a sync has finished.

        Without this the table still promised to download rows that are already downloaded, and the
        primary button kept saying "Sincronizar N itens" for a run that had just completed.
        """
        with self._lock:
            preview = self._preview
        if not preview:
            return
        rows = [dict(row, kind="unchanged") if row.get("kind") in ("new", "revised") else row
                for row in (preview.get("rows") or [])]
        self._set_preview({"rows": rows, "counts": {"new": 0, "revised": 0, "total": 0,
                                                    "unchanged": int(counts.get("new") or 0)
                                                    + int(counts.get("revised") or 0)
                                                    + int(counts.get("unchanged") or 0),
                                                    "skipped": int(counts.get("skipped") or 0),
                                                    "blind": int(counts.get("blind") or 0)}})

    def cancel(self) -> dict:
        """Stop the live run: the flag the engine polls, plus the Phase 1 kill for a stuck transfer."""
        if not self._busy():
            return _ok(cancelled=False)
        pull.request_cancel()
        with self._lock:
            self._run["cancelled"] = True
        self._append_log("a cancelar… o browser que lançámos é fechado")
        return _ok(cancelled=True)

    # -- polling -------------------------------------------------------------------------------
    def poll(self, payload: Any = None) -> dict:
        """Everything that changed since `cursor`: the run, per-course progress, new log lines."""
        cursor = (payload or {}).get("cursor", 0) if isinstance(payload, dict) else 0
        if isinstance(cursor, bool) or not isinstance(cursor, int) or cursor < 0:
            return _err(E_BAD_ARGS, "Cursor inválido.")
        with self._lock:
            run = dict(self._run)
            progress = [{"course": k, **v} for k, v in self._progress.items()]
            lines = self._log_tail(cursor)
            new_cursor = self._log_cursor
            preview = self._preview
            last = self._last_run
        return _ok(run=run, progress=progress, log={"lines": lines, "cursor": new_cursor},
                   preview=preview, last_run=last)

    # -- report --------------------------------------------------------------------------------
    def report(self, payload: Any = None) -> dict:
        """Write a standalone HTML report of the last run into the inbox, and return its path."""
        fmt = (payload or {}).get("format", "html") if isinstance(payload, dict) else "html"
        if fmt != "html":
            return _err(E_BAD_ARGS, "Só existe o formato HTML.")
        if self._uni_root is None:
            return _err(E_NO_ROOT, "Escolhe primeiro a pasta do uni.")
        try:
            manifest = json.loads(UniPaths(self._uni_root).sync_json.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return _err(E_FAILED, "Ainda não há nenhuma sincronização para relatar.")
        stamp = datetime.datetime.now().strftime("%Y-%m-%d-%H%M")
        try:
            target = safe_join(self._uni_root, "_INBOX", f"relatorio-moodle-{stamp}.html")
        except PathEscape:
            return _err(E_OUTSIDE_ROOT, "O caminho do relatório sairia da pasta do uni.")
        try:
            target.write_text(self._render_report(manifest), encoding="utf-8")
        except OSError as exc:
            return _err(E_FAILED, "Não consegui escrever o relatório.", str(exc))
        return _ok(path=str(target))

    def _render_report(self, manifest: dict) -> str:
        """A single self-contained page. Every Moodle string is escaped: this file is opened in a
        browser, so a course named `<script>` must not become script."""
        import html as html_mod

        rows = []
        for course in manifest.get("courses") or []:
            if not isinstance(course, dict):
                continue
            rows.append(f"<h2>{html_mod.escape(str(course.get('name', '')))}</h2>")
            files = [f for f in course.get("files") or [] if isinstance(f, dict)]
            if not files:
                rows.append("<p class=muted>sem ficheiros</p>")
                continue
            rows.append("<table><tr><th>Aula</th><th>Ficheiro</th><th>O quê</th><th>KB</th></tr>")
            for item in files:
                size = int(item.get("bytes") or 0) / 1024
                rows.append("<tr><td>{}</td><td>{}</td><td>{}</td><td>{:.0f}</td></tr>".format(
                    html_mod.escape(str(item.get("section", "")))[:40],
                    html_mod.escape(str(item.get("name") or item.get("url", ""))),
                    html_mod.escape(str(item.get("action", ""))), size))
            rows.append("</table>")
        totals = manifest.get("totals") or {}
        return (
            "<!DOCTYPE html><html lang=pt><meta charset=utf-8>"
            "<title>Moodle → Hermes</title>"
            "<style>body{font:14px/1.5 'Segoe UI',system-ui,sans-serif;max-width:60rem;"
            "margin:2rem auto;padding:0 1rem;color:#1b1b1b}"
            "h1{font-size:1.4rem}h2{font-size:1.05rem;margin-top:1.6rem}"
            "table{border-collapse:collapse;width:100%;font-size:.85rem}"
            "th,td{text-align:left;padding:.3rem .5rem;border-bottom:1px solid #e3e3e3}"
            "th{font-weight:600}.muted{color:#6b6b6b}</style>"
            f"<h1>Moodle → Hermes — {html_mod.escape(str(manifest.get('at', '')))}</h1>"
            f"<p class=muted>{html_mod.escape(str(manifest.get('base', '')))} · "
            f"{int(totals.get('downloaded') or 0)} novos · "
            f"{int(totals.get('revised') or 0)} revistos</p>"
            + "".join(rows) + "</html>")

    # -- open folder ---------------------------------------------------------------------------
    def open_folder(self, payload: Any = None) -> dict:
        """Open one of the configured folders in Explorer. Enum only; the path never comes from JS."""
        which = (payload or {}).get("which") if isinstance(payload, dict) else None
        if which not in OPEN_TARGETS:
            return _err(E_BAD_ARGS, "Pasta desconhecida.")
        target = self._folder_for(which)
        if target is None:
            return _err(E_NO_ROOT, "Escolhe primeiro a pasta do uni.")
        resolved = self._resolve_inside_roots(target)
        if resolved is None:
            return _err(E_OUTSIDE_ROOT, "Essa pasta não está dentro de nenhuma raiz configurada.")
        if not resolved.exists():
            return _err(E_NO_ROOT, "Essa pasta ainda não existe.")
        try:
            self._open_path(resolved)
        except Exception as exc:
            return _err(E_FAILED, "Não consegui abrir a pasta.", str(exc))
        return _ok(path=str(resolved))

    def _folder_for(self, which: str) -> Path | None:
        if which == "logs":
            return self._dirs.logs
        if self._uni_root is None:
            return None
        paths = UniPaths(Path(self._uni_root))
        return {"inbox": paths.inbox, "classes": paths.classes, "root": paths.root}[which]

    def _resolve_inside_roots(self, target: Path) -> Path | None:
        """The last check before a shell call: the path must resolve inside a CONFIGURED root.

        Resolving means a symlink or a `..` that steps out is refused here, not in the caller.
        """
        roots = [Path(self._uni_root)] if self._uni_root else []
        roots.append(self._dirs.data)
        roots.append(self._dirs.config)
        try:
            resolved = Path(target).expanduser().resolve()
        except OSError:
            return None
        for root in roots:
            try:
                base = root.expanduser().resolve()
            except OSError:
                continue
            if resolved == base or resolved.is_relative_to(base):
                return resolved
        return None

    def _open_path(self, path: Path) -> None:
        """Hand a folder to the OS file manager. No shell, no command string, no process spawn.

        `os.startfile` is the Windows answer and the shipped one: it takes one path and does not
        build a command line. The POSIX branch exists so the app can be exercised in development
        and deliberately uses `webbrowser` - a stdlib call with no exec surface at all - rather
        than spawning `xdg-open`, so the package keeps zero process-creation code.
        """
        if os.name == "nt":
            os.startfile(str(path))                     # type: ignore[attr-defined]
            return
        webbrowser.open(path.as_uri())

    # -- window --------------------------------------------------------------------------------
    def window_action(self, payload: Any = None) -> dict:
        """Control the frameless window: minimize, toggle_maximize, or resize_start."""
        if not isinstance(payload, dict):
            return _err(E_BAD_ARGS, "Pedido de janela inválido.")
        action = payload.get("action")
        if action not in self.WINDOW_ACTIONS:
            return _err(E_BAD_ARGS, "Ação de janela desconhecida.")
        window = self._window
        if action == "minimize":
            if window is not None:
                try:
                    window.minimize()
                except Exception:
                    pass
            return _ok(action="minimize")
        if action == "toggle_maximize":
            native_max = self._is_window_maximized(window) if window is not None else None
            is_max = self._maximized if native_max is None else native_max
            if window is not None:
                try:
                    if is_max:
                        window.restore()
                    else:
                        window.maximize()
                except Exception:
                    pass
            self._maximized = not is_max
            return _ok(action="toggle_maximize", maximized=self._maximized)
        if action == "drag_start":
            if window is not None and os.name == "nt":
                self._win32_nc_action(window, 2)        # HTCAPTION: native drag + Aero Snap
            return _ok(action="drag_start")
        edge = payload.get("edge")
        if edge not in self.RESIZE_EDGES:
            return _err(E_BAD_ARGS, "Margem de redimensionamento inválida.")
        if window is not None and os.name == "nt":
            self._win32_start_resize(window, edge)
        return _ok(action="resize_start", edge=edge)

    @staticmethod
    def _win32_hwnd(window: Any) -> int | None:
        native = getattr(window, "native", None)
        handle = getattr(native, "Handle", None)
        if handle is None:
            return None
        try:
            return int(handle.ToInt64())
        except Exception:
            return None

    @classmethod
    def _is_window_maximized(cls, window: Any) -> bool | None:
        """Query the real Win32 maximized state. `window.maximized` in pywebview is only the
        initial constructor flag and never updates after `maximize()` / `restore()`."""
        if os.name != "nt":
            return None
        hwnd = cls._win32_hwnd(window)
        if hwnd is None:
            return None
        try:
            import ctypes
            return bool(ctypes.windll.user32.IsZoomed(hwnd))
        except Exception:
            return None

    @classmethod
    def _win32_nc_action(cls, window: Any, ht: int) -> None:
        """Hand titlebar drag (HTCAPTION=2) or edge resize (HTLEFT..HTBOTTOMRIGHT) to Win32 DWM.

        `js_api` calls run on a Python worker thread, not the WinForms UI thread that owns `hwnd`.
        `ReleaseCapture()` only acts on the calling thread, so marshaling onto the UI thread via
        `native.BeginInvoke(Action(...))` is required for Windows to release WebView2's mouse
        capture and enter the native move/resize modal loop without blocking the JS bridge.
        """
        native = getattr(window, "native", None)
        hwnd = cls._win32_hwnd(window)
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

    @classmethod
    def _win32_start_resize(cls, window: Any, edge: str) -> None:
        """Hand edge-drag resizing back to native Windows DWM hit-testing."""
        ht_map = {"w": 10, "e": 11, "n": 12, "nw": 13, "ne": 14, "s": 15, "sw": 16, "se": 17}
        ht = ht_map.get(edge)
        if ht:
            cls._win32_nc_action(window, ht)

    # -- quit ----------------------------------------------------------------------------------
    def quit(self) -> dict:
        """Close the window. Cancel first, so a live run cannot outlive the UI."""
        if self._busy():
            pull.request_cancel()
        self._drop_session()          # a closed window holds no session: the cookies go now
        window = self._window
        if window is not None:
            try:
                window.destroy()
            except Exception:
                pass
        return _ok()

    # -- run plumbing --------------------------------------------------------------------------
    def _busy(self) -> bool:
        with self._lock:
            return bool(self._run["running"])

    def _start_worker(self, phase: str, work: Callable[[], Any], **run_extra) -> None:
        """Run `work` on ONE long-lived thread per run: Playwright is thread-affine.

        `collect` is an optional callable given the run's exit code after it finishes; whatever it
        returns is merged into `last_run` (it is how a finished sync publishes its own totals).
        `targets` and `mode` are the page's run metadata and stay on the run, not on the closure.
        """
        collect = run_extra.pop("collect", None)
        pull.reset_cancel()
        with self._lock:
            self._run = {"id": self._run["id"] + 1, "running": True, "phase": phase,
                         "done": 0, "total": 0, "course": "", "cancelled": False,
                         "targets": 0, "mode": "", **run_extra,
                         "started": datetime.datetime.now().isoformat(timespec="seconds")}
            self._progress = {}
            run_id = self._run["id"]

        def loop():
            outcome = PHASE_ERROR
            detail = ""
            code_value = ""
            extra: dict = {}
            try:
                code = work()
                if collect is not None and code in (0, 1):
                    # A real run that reached the end has a manifest on disk. Read it HERE, in the
                    # worker, while `_run.running` is still true: the page's first poll after the
                    # run therefore sees the totals and the rows in the same payload as `done`.
                    try:
                        extra = collect(code) or {}
                    except Exception as exc:                # never let bookkeeping fail a run
                        self._append_log(f"não consegui reler o manifesto: {exc}")
                if pull.cancel_requested():
                    outcome = PHASE_CANCELLED
                elif code in (0, None):
                    outcome = PHASE_DONE
                elif code == 2 and phase in (PHASE_SYNCING, PHASE_PREVIEW, "login", "courses"):
                    # 2 means the run could not start: no session, or no UC in that year. The two
                    # need different answers (Entrar vs "wrong year"), so the engine's own last
                    # words decide - and the page gets a code, never a Python traceback.
                    outcome = PHASE_ERROR
                    self._drop_session()
                    code_value = self._no_session_reason()
                    detail = code_value
                else:
                    outcome = PHASE_ERROR
                    detail = f"exit {code}"
            except pull.Cancelled:
                outcome = PHASE_CANCELLED
                self._set_session("unknown", None)
            except pull.Unreachable as exc:
                outcome = PHASE_ERROR
                code_value = "offline"
                detail = str(exc)
                self._append_log(f"sem rede: {exc}")
            except Exception as exc:
                outcome = PHASE_ERROR
                detail = f"{type(exc).__name__}: {exc}"
                self._append_log(f"erro: {detail}")
                self._append_log(traceback.format_exc(limit=2))
            finally:
                with self._lock:
                    if self._run["id"] == run_id:
                        self._run["running"] = False
                        self._run["phase"] = outcome
                        self._run["error"] = code_value
                        self._last_run = {"id": run_id, "phase": outcome,
                                          "at": self._run.get("started"), "detail": detail,
                                          "reason": code_value}
                        # `extra` can only carry data the run itself produced. A cancelled or
                        # failed run keeps whatever it does not publish, never a stale total.
                        self._last_run.update(extra)
                pull.reset_cancel()

        self._thread = threading.Thread(target=loop, name=f"mh-{phase}", daemon=True)
        self._thread.start()

    def _no_session_reason(self) -> str:
        """Which exit 2 was it? The engine logs one line for each; read the newest."""
        with self._lock:
            lines = self._log_lines[-25:]
        for line in reversed(lines):
            if "no UC at all" in line:
                return ENGINE_NO_COURSES
        return ENGINE_NO_SESSION

    def _set_phase(self, phase: str, **extra) -> None:
        with self._lock:
            self._run["phase"] = phase
            self._run.update({k: v for k, v in extra.items() if k in ("course", "done", "total")})

    def _set_preview(self, preview: dict) -> None:
        with self._lock:
            self._preview = preview

    def _append_log(self, line: str) -> None:
        with self._lock:
            self._log_lines.append(str(line))
            if len(self._log_lines) > MAX_LOG_LINES:
                drop = len(self._log_lines) - MAX_LOG_LINES
                self._log_lines = self._log_lines[drop:]
            self._log_cursor += 1

    def _log_tail(self, cursor: int) -> list[str]:
        with self._lock:
            skip = max(0, min(cursor, self._log_cursor))
            return self._log_lines[skip:]

    # -- argument validation -------------------------------------------------------------------
    def _course_ids(self, payload: Any) -> list[str] | dict:
        """`course_ids` is a list of course-name strings that must exist in the inventory."""
        if payload is None:
            return []
        if not isinstance(payload, dict):
            return _err(E_BAD_ARGS, "Pedido inválido.")
        ids = payload.get("course_ids", [])
        if not isinstance(ids, list) or len(ids) > MAX_COURSE_IDS:
            return _err(E_BAD_ARGS, "Lista de UCs inválida.")
        if not all(isinstance(i, str) and 0 < len(i) <= 200 for i in ids):
            return _err(E_BAD_ARGS, "Lista de UCs inválida.")
        known = {c["id"] for c in self._courses_view()}
        unknown = [i for i in ids if known and i not in known]
        if unknown:
            return _err(E_BAD_ARGS, "UC desconhecida.", unknown[0])
        return ids

    def _require_session(self) -> dict | None:
        """Refuse only a session we have OBSERVED to be dead. Unobserved is not an error."""
        with self._lock:
            state = self._session.get("state")
        if state == "signed_out":
            return _err(E_SESSION, "A sessão terminou. Entra de novo para continuar.")
        return None

    def _no_browser(self) -> dict:
        tried = self._browser_info()["tried"]
        detail = ", ".join(Path(p).name for p in tried) if tried else "nenhum caminho encontrado"
        return _err(E_NO_BROWSER,
                    "Não encontrei nenhum browser instalado. Instala o Edge, o Chrome ou o Brave.",
                    detail)

    # -- test seam -----------------------------------------------------------------------------
    def _set_session(self, state: str, expires: str | None = None) -> None:
        """Record what the engine observed. Written only by a run, never by the page."""
        with self._lock:
            self._session = {"state": state, "expires": expires}
