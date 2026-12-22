"""Regenerate docs/screenshots/ from the SHIPPED UI, in light and dark.

Same approach the 28/11 set used: the real `index.html` over `file://`, with a stub
`window.pywebview.api` injected BEFORE app code boots, so no mock code ever enters the package.
Every sentence on screen is produced by `render()` from `strings.js` - nothing is hand-typed.

Fictional data only: `C:\\Users\\student\\uni`, four anonymous courses, a generic Moodle host.
A negative check at the end fails the run if personal data creeps in.

    python scripts/make_screenshots.py
"""
from __future__ import annotations

import functools
import http.server
import json
import sys
import threading
from pathlib import Path

from playwright.sync_api import sync_playwright

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO / "src"))
from moodle_hermes import __version__ as APP_VERSION
UI = REPO / "src" / "moodle_hermes" / "app" / "ui"
OUT = REPO / "docs" / "screenshots"
PAGE = (UI / "index.html").as_uri()

ROOT = r"C:\Users\student\uni"

COURSES = [
    {"id": "Algorithms", "name": "Algorithms", "label": "Algorithms", "class": "ALG", "new": 3},
    {"id": "Operating Systems", "name": "Operating Systems", "label": "Operating Systems",
     "class": "OS", "new": 2},
    {"id": "Databases", "name": "Databases", "label": "Databases", "class": "DB", "new": 0},
    {"id": "Computer Networks", "name": "Computer Networks", "label": "Computer Networks",
     "class": "NET", "new": 1},
]

ROWS = [
    {"course": "Algorithms", "section": "T2 - Greedy", "name": "A3_greedy_notes.pdf", "kind": "new", "size": 2_450_000},
    {"course": "Algorithms", "section": "T2 - Greedy", "name": "A2_dp_slides.pdf", "kind": "revised", "size": 4_120_000},
    {"course": "Operating Systems", "section": "T1 - Processes", "name": "os_lab2.zip", "kind": "new", "size": 890_000},
    {"course": "Computer Networks", "section": "T3 - Routing", "name": "Lecture 07 - Routing",
     "kind": "blind", "size": 0},
    {"course": "Databases", "section": "T1 - Relational", "name": "db_schema.sql", "kind": "unchanged", "size": 14_300},
]

SETTINGS = {
    "routing": {"ALG": "ALG", "OS": "OS", "DB": "DB", "NET": "NET"},
    "year": "auto",
    "browser": {"preferred": "brave", "session_mode": "persistent", "executable": None},
    "sync": {"delay_s": 0.3, "auto_file": False, "skip_own_submissions": True,
             "skip_url_patterns": ["Nova pasta"]},
    "moodle": {"base_url": "https://moodle.example.edu", "idp_hosts": ["idp.example.edu"]},
}

BASE = {
    "notice": None,
    "profile": {"name": "Default", "uni_root": ROOT},
    "profiles": [{"name": "Default", "uni_root": ROOT, "default": True}],
    "session": {"state": "ok", "expires": None},
    "browser": {"found": True, "name": "brave", "label": "Brave",
                "path": r"C:\Program Files\BraveSoftware\Brave-Browser\Application\brave.exe",
                "tried": []},
    "root": {"path": ROOT, "exists": True, "why": ""},
    "courses": COURSES,
    "preview": None,
    "last_run": None,
    "legacy_profiles": [],
    "log": {"lines": [], "cursor": 0},
    "settings": SETTINGS,
    "version": APP_VERSION,
}

IDLE_RUN = {"id": 1, "running": False, "phase": "idle", "done": 0, "total": 0, "course": "",
            "cancelled": False, "targets": 0, "mode": "", "error": ""}

SEED = """(payload) => {
    const state = payload.state;
    window.pywebview = {api: {}};
    const fixed = {
        get_state: () => ({ok: true, ...state}),
        poll: () => ({ok: true, run: state.run, progress: [], log: {lines: [], cursor: 0},
                      preview: state.preview, last_run: state.last_run}),
        save_settings: () => ({ok: true, warnings: []}),
        open_folder: () => ({ok: true, path: state.root.path}),
        report: () => ({ok: true, path: state.root.path}),
        pick_folder: () => ({ok: true}),
        login: () => ({ok: true}),
        sign_out: () => ({ok: true}),
        list_courses: () => ({ok: true}),
        preview: () => ({ok: true}),
        sync: () => ({ok: true}),
        file_now: () => ({ok: true, filed: true}),
        cancel: () => ({ok: true}),
        window_action: () => ({ok: true, maximized: false}),
        check_updates: () => ({ok: true, current: state.version, latest: state.version, update_available: false, url: ""}),
        quit: () => ({ok: true}),
    };
    Object.assign(window.pywebview.api, fixed);
    window.__cspViolations = [];
    document.addEventListener("securitypolicyviolation", (event) => {
        window.__cspViolations.push(event.violatedDirective + " " + event.blockedURI);
    });
}"""


def state(**over) -> dict:
    data = json.loads(json.dumps(BASE))
    data.update(over)
    return data


def scene_step1(page):
    page.evaluate(SEED, {"state": state(run=IDLE_RUN)})
    page.evaluate("() => refresh()")
    page.evaluate("() => setView('step-1')")


def scene_step2(page):
    page.evaluate(SEED, {"state": state(run=IDLE_RUN)})
    page.evaluate("() => refresh()")
    page.evaluate("() => setView('step-2')")
    page.evaluate("() => { S.selected = new Set(['Algorithms', 'Operating Systems',"
                  " 'Computer Networks']); render(S.state); }")


def scene_step3(page):
    """A finished run: the Pronto card and the table of what just landed."""
    done_run = {"id": 2, "running": False, "phase": "done", "done": 8, "total": 8,
                "course": "Computer Networks", "cancelled": False, "targets": 3, "mode": "sync",
                "error": ""}
    preview = {"counts": {"new": 3, "revised": 1, "unchanged": 1, "blind": 1},
               "rows": ROWS, "targets": 3}
    last_run = {"totals": {"new": 3, "revised": 1, "unchanged": 1}, "elapsed_s": 3.4, "bytes": 7_460_000, "filed": False}
    page.evaluate(SEED, {"state": state(run=done_run, preview=preview, last_run=last_run)})
    page.evaluate("() => refresh()")
    page.evaluate("() => setView('step-3')")
    page.evaluate("() => { S.phase = 'done'; renderPreview(S.preview); renderRun(S.state); setStatus(footerDoneLine(S.state.last_run, S.state.last_run.totals), 'ok'); }")


def scene_settings(page):
    page.evaluate(SEED, {"state": state(run=IDLE_RUN)})
    page.evaluate("() => refresh()")
    page.evaluate("() => openSettings('sync')")


SCENES = {"step1-destination": scene_step1, "step2-courses": scene_step2,
          "step3-sync": scene_step3, "settings": scene_settings}


def capture(browser, base: str, scheme: str, suffix: str) -> list[Path]:
    ctx = browser.new_context(viewport={"width": 1120, "height": 760}, device_scale_factor=2,
                              color_scheme=scheme)
    made = []
    for name, builder in SCENES.items():
        page = ctx.new_page()
        page.goto(f"{base}/index.html", wait_until="load")
        builder(page)
        # A saved `mh.theme` outranks the emulated OS scheme, so pin it to the scheme being shot.
        page.evaluate("(scheme) => { try { localStorage.setItem('mh.theme', scheme); }"
                      " catch (e) {} applyTheme(scheme); }", scheme)
        page.wait_for_timeout(250)
        violations = page.evaluate("() => window.__cspViolations || []")
        assert violations == [], f"{name} ({scheme}): CSP violation {violations}"
        path = OUT / f"{name}{suffix}.png"
        page.screenshot(path=str(path))
        made.append(path)
        page.close()
    ctx.close()
    return made


def serve(directory: Path):
    """A loopback server for the page. `file://` gives every CSS `mask-image: url(...)` an opaque
    origin, so Chromium blocks the icon masks and the logo and every glyph render as blank boxes."""
    handler = functools.partial(http.server.SimpleHTTPRequestHandler, directory=str(directory))
    httpd = http.server.ThreadingHTTPServer(("127.0.0.1", 0), handler)
    thread = threading.Thread(target=httpd.serve_forever, daemon=True)
    thread.start()
    return httpd, f"http://127.0.0.1:{httpd.server_address[1]}"


def main() -> int:
    OUT.mkdir(parents=True, exist_ok=True)
    httpd, base = serve(UI)
    try:
        with sync_playwright() as pw:
            from moodle_hermes.browser import find_executable

            _name, exe = find_executable()
            launch_opts = {"headless": True, "args": ["--disable-gpu"]}
            if exe:
                launch_opts["executable_path"] = exe
            browser = pw.chromium.launch(**launch_opts)
            made = capture(browser, base, "light", "")
            made += capture(browser, base, "dark", "-dark")
            browser.close()
    finally:
        httpd.shutdown()

    # Guardrail: the text is baked into pixels, so ensure the seed data stays strictly generic.
    blob = json.dumps({"courses": COURSES, "rows": ROWS, "root": ROOT, "settings": SETTINGS,
                       "base": BASE}, ensure_ascii=False).lower()
    assert "@" not in blob, "fictional demo data must not contain email addresses"
    assert "c:\\\\users\\\\student\\\\uni" in blob, "expected generic demo root path"
    for path in made:
        print(f"{path.name}: {path.stat().st_size} bytes")
    return 0


if __name__ == "__main__":
    sys.exit(main())
