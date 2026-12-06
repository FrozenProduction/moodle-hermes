"""The theme toggle and the Step 2 chips, measured in a REAL page.

Why a browser and not just the source: every assertion below is about something a static read
cannot see. `getComputedStyle` is the only way to know that a masked span's mask URL actually
resolved, that `data-theme` moved the background from #F3F3F3 to #1B1B1B, and that an unselected
chip's tick is invisible rather than merely styled to be. The source tests in
`test_ui_csp.py` say the rules exist; this file says they render.

The page is served from `file://` on purpose. That is the shipped condition (WebView2 loads the
same directory the same way), and it is the only way to catch a regression that a loopback origin
would hide: under `file://` the document has an opaque origin, `script-src 'self'` has to match
real files, and a CSP violation shows up as a dead listener rather than as a thrown error.

Everything here is derived from the shipped files: the page is `index.html` as it is packaged, the
state is injected through the same `window.pywebview.api` the app itself calls, and every string
compared against is read out of `strings.js` by the page. No sentence is retyped here.
"""
from __future__ import annotations

import json
from pathlib import Path

import pytest

from conftest import chromium_launchopts

pytestmark = pytest.mark.browser

UI = Path(__file__).resolve().parents[1] / "src" / "moodle_hermes" / "app" / "ui"
PAGE = (UI / "index.html").as_uri()

# The same fictional tree the README screenshots use. Nothing here identifies a person or a school.
ROOT = r"C:\Users\student\uni"

COURSES = [
    {"id": "Algorithms", "name": "Algorithms", "label": "Algorithms", "class": "ALG", "new": 3},
    {"id": "Operating Systems", "name": "Operating Systems", "label": "Operating Systems",
     "class": "OS", "new": 2},
    {"id": "Databases", "name": "Databases", "label": "Databases", "class": "DB", "new": 0},
    {"id": "Computer Networks", "name": "Computer Networks", "label": "Computer Networks",
     "class": "NET", "new": 1},
]

STATE = {
    "notice": None,
    "profile": {"name": "Default", "uni_root": ROOT},
    "profiles": [{"name": "Default", "uni_root": ROOT, "default": True}],
    "session": {"state": "ok", "expires": None},
    "browser": {"found": True, "name": "brave", "label": "Brave",
                "path": r"C:\Program Files\BraveSoftware\Brave-Browser\Application\brave.exe",
                "tried": []},
    "root": {"path": ROOT, "exists": True, "why": ""},
    "courses": COURSES,
    "run": {"id": 1, "running": False, "phase": "idle", "done": 0, "total": 0, "course": "",
            "cancelled": False, "targets": 0, "mode": "", "error": ""},
    "preview": None,
    "last_run": None,
    "legacy_profiles": [],
    "log": {"lines": [], "cursor": 0},
    "settings": {
        "routing": {"ALG": "ALG", "OS": "OS", "DB": "DB", "NET": "NET"},
        "year": "auto",
        "browser": {"preferred": "brave", "session_mode": "persistent", "executable": None},
        "sync": {"delay_s": 0.3, "auto_file": False, "skip_url_patterns": []},
        "moodle": {"base_url": "https://moodle.example.edu"},
    },
    "version": "1.0.0",
}

# Installed before any app code runs: the bridge the window would have, answering from STATE.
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
        cancel: () => ({ok: true}),
        window_action: () => ({ok: true, maximized: false}),
        quit: () => ({ok: true}),
    };
    Object.assign(window.pywebview.api, fixed);
    window.__cspViolations = [];
    document.addEventListener("securitypolicyviolation", (event) => {
        window.__cspViolations.push(event.violatedDirective + " " + event.blockedURI);
    });
}"""


@pytest.fixture(scope="module")
def page():
    from playwright.sync_api import sync_playwright

    with sync_playwright() as p:
        browser = p.chromium.launch(**chromium_launchopts())
        context = browser.new_context(viewport={"width": 1120, "height": 760},
                                      color_scheme="light")
        page = context.new_page()
        page.goto(PAGE, wait_until="load")
        page.evaluate(SEED, {"state": json.loads(json.dumps(STATE))})
        page.evaluate("() => refresh()")
        page.wait_for_timeout(200)
        yield page
        context.close()
        browser.close()


def fresh(page, scheme: str = "light"):
    """A clean page in a fresh storage state, so a saved `mh.theme` cannot leak between tests."""
    page.evaluate("() => { try { localStorage.clear(); } catch (e) {} }")
    page.emulate_media(color_scheme=scheme)
    page.goto(PAGE, wait_until="load")
    page.evaluate(SEED, {"state": json.loads(json.dumps(STATE))})
    page.evaluate("() => refresh()")
    page.wait_for_timeout(150)
    page.evaluate("() => setView('step-1')")
    return page


@pytest.fixture
def clean(page):
    return fresh(page, "light")


def bg(page) -> str:
    return page.evaluate("() => getComputedStyle(document.body).backgroundColor")


LIGHT_BG = "rgb(243, 243, 243)"
DARK_BG = "rgb(27, 27, 27)"


class TestToggleExistsAndIsWired:
    def test_the_button_is_in_the_topbar_before_definicoes(self, clean):
        topbar = clean.evaluate("""() => {
            const bar = document.querySelector('.topbar');
            const ids = [...bar.querySelectorAll('button')].map((b) => b.id);
            return ids;
        }""")
        assert ids_ordered(topbar, "btn-theme", "btn-settings"), topbar

    def test_it_is_a_quiet_button_with_a_name_and_a_square(self, clean):
        info = clean.evaluate("""() => {
            const b = document.getElementById('btn-theme');
            const r = b.getBoundingClientRect();
            return {cls: b.className, type: b.type, label: b.getAttribute('aria-label'),
                    title: b.title, pressed: b.getAttribute('aria-pressed'),
                    w: Math.round(r.width), h: Math.round(r.height)};
        }""")
        assert "btn--quiet" in info["cls"], info
        assert info["type"] == "button", info
        assert info["label"], info
        assert info["title"] == info["label"], info
        assert info["w"] == info["h"] == 32, info
        # A button whose NAME changes with the state must not also claim a pressed state: a reader
        # would hear «Mudar para modo claro, pressed», which contradicts what pressing it does.
        assert info["pressed"] is None, info

    def test_it_stands_the_same_height_as_definicoes_and_sits_beside_it(self, clean):
        box = clean.evaluate("""() => {
            const a = document.getElementById('btn-theme').getBoundingClientRect();
            const b = document.getElementById('btn-settings').getBoundingClientRect();
            return {a: [a.top, a.bottom, a.height, a.right], b: [b.top, b.bottom, b.height, b.left]};
        }""")
        assert box["a"][2] == box["b"][2] == 32, box
        assert abs(box["a"][0] - box["b"][0]) <= 1, f"tops differ: {box}"
        gap = box["b"][3] - box["a"][3]
        # 4 px: the two controls share one group (`.topbar__actions`), so their hover washes stay
        # just apart while the pair reads as one cluster rather than two unrelated buttons.
        assert gap == 4, f"the gap to Definições is {gap} px, not the 4 px of the group"


def ids_ordered(ids, first, second):
    return first in ids and second in ids and ids.index(first) < ids.index(second)


class TestToggling:
    def test_it_starts_following_a_light_os(self, clean):
        assert clean.evaluate("() => document.documentElement.dataset.theme") == "light"
        assert bg(clean) == LIGHT_BG
        assert clean.evaluate("() => document.getElementById('btn-theme-icon')"
                              ".getAttribute('data-icon')") == "moon"

    def test_one_click_makes_it_dark_and_flips_the_glyph(self, clean):
        clean.click("#btn-theme")
        theme = clean.evaluate("() => document.documentElement.dataset.theme")
        glyph = clean.evaluate("() => document.getElementById('btn-theme-icon')"
                               ".getAttribute('data-icon')")
        assert theme == "dark", theme
        assert bg(clean) == DARK_BG, bg(clean)
        assert glyph == "sun", glyph
        label = clean.evaluate("() => document.getElementById('btn-theme')"
                               ".getAttribute('aria-label')")
        assert label == clean.evaluate("() => STR.app.themeToLight"), label

    def test_a_second_click_comes_back(self, clean):
        clean.click("#btn-theme")
        clean.click("#btn-theme")
        assert clean.evaluate("() => document.documentElement.dataset.theme") == "light"
        assert bg(clean) == LIGHT_BG
        assert clean.evaluate("() => document.getElementById('btn-theme-icon')"
                              ".getAttribute('data-icon')") == "moon"

    def test_the_choice_survives_a_reload(self, clean):
        clean.click("#btn-theme")
        clean.reload(wait_until="load")
        clean.evaluate(SEED, {"state": json.loads(json.dumps(STATE))})
        clean.evaluate("() => refresh()")
        clean.wait_for_timeout(150)
        assert clean.evaluate("() => document.documentElement.dataset.theme") == "dark"
        assert clean.evaluate("() => localStorage.getItem('mh.theme')") == "dark"
        assert bg(clean) == DARK_BG

    def test_a_saved_light_beats_a_dark_os(self, clean):
        clean.evaluate("() => localStorage.setItem('mh.theme', 'light')")
        clean.emulate_media(color_scheme="dark")
        clean.reload(wait_until="load")
        clean.evaluate(SEED, {"state": json.loads(json.dumps(STATE))})
        clean.evaluate("() => refresh()")
        clean.wait_for_timeout(150)
        assert clean.evaluate("() => document.documentElement.dataset.theme") == "light"
        assert bg(clean) == LIGHT_BG, "the OS overrode an explicit light choice"

    def test_with_no_override_it_follows_the_os(self, clean):
        clean.emulate_media(color_scheme="dark")
        clean.reload(wait_until="load")
        clean.evaluate(SEED, {"state": json.loads(json.dumps(STATE))})
        clean.evaluate("() => refresh()")
        clean.wait_for_timeout(150)
        assert clean.evaluate("() => document.documentElement.dataset.theme") == "dark"
        assert bg(clean) == DARK_BG

    def test_an_os_flip_repaints_an_un_overridden_window(self, clean):
        assert bg(clean) == LIGHT_BG
        clean.emulate_media(color_scheme="dark")
        clean.wait_for_timeout(150)
        assert clean.evaluate("() => document.documentElement.dataset.theme") == "dark"
        assert bg(clean) == DARK_BG
        assert clean.evaluate("() => document.getElementById('btn-theme-icon')"
                              ".getAttribute('data-icon')") == "sun"

    def test_an_override_ignores_a_later_os_flip(self, clean):
        clean.click("#btn-theme")                     # explicit dark
        clean.emulate_media(color_scheme="light")
        clean.wait_for_timeout(150)
        assert clean.evaluate("() => document.documentElement.dataset.theme") == "dark"
        assert bg(clean) == DARK_BG

    def test_the_os_is_still_followed_after_the_override_is_cleared(self, clean):
        clean.click("#btn-theme")
        clean.evaluate("() => localStorage.removeItem('mh.theme')")
        clean.emulate_media(color_scheme="dark")
        clean.wait_for_timeout(50)
        # the element still carries data-theme; what matters is that initTheme() re-derives it
        clean.reload(wait_until="load")
        clean.evaluate(SEED, {"state": json.loads(json.dumps(STATE))})
        clean.evaluate("() => refresh()")
        clean.wait_for_timeout(150)
        assert clean.evaluate("() => document.documentElement.dataset.theme") == "dark"

    def test_toggling_raises_no_csp_violation(self, clean):
        clean.click("#btn-theme")
        clean.click("#btn-theme")
        clean.wait_for_timeout(100)
        violations = clean.evaluate("() => window.__cspViolations || []")
        assert violations == [], violations

    def test_the_theme_never_calls_the_bridge(self, clean):
        """`Api.METHODS` is 13 and fixed; a theme that saved itself would be a 14th."""
        calls = clean.evaluate("""() => {
            const seen = [];
            const api = window.pywebview.api;
            for (const name of Object.keys(api)) {
                const original = api[name];
                api[name] = (...args) => { seen.push(name); return original(...args); };
            }
            document.getElementById('btn-theme').click();
            return seen;
        }""")
        assert "save_settings" not in calls, calls
        assert calls == [], calls

    def test_native_controls_follow_the_theme(self, clean):
        assert clean.evaluate("() => getComputedStyle(document.documentElement).colorScheme") \
            == "light"
        clean.click("#btn-theme")
        assert clean.evaluate("() => getComputedStyle(document.documentElement).colorScheme") \
            == "dark"


class TestChipsInTheBrowser:
    def test_unselected_chips_hide_the_tick_and_selected_ones_show_it(self, clean):
        clean.evaluate("() => setView('step-2')")
        clean.evaluate("() => setAllSelected(false)")
        hidden = clean.evaluate("""() => [...document.querySelectorAll('.chip')].map((chip) => {
            const tick = chip.querySelector('.chip__check .i');
            const style = getComputedStyle(tick);
            return {pressed: chip.getAttribute('aria-pressed'), opacity: style.opacity,
                    mask: style.maskImage || style.webkitMaskImage,
                    w: tick.getBoundingClientRect().width};
        })""")
        assert all(item["pressed"] == "false" for item in hidden), hidden
        assert all(item["opacity"] == "0" for item in hidden), hidden
        # the mask really resolved: an unresolved url() would leave the box blank in both states
        assert all("check.svg" in (item["mask"] or "") for item in hidden), hidden
        assert all(item["w"] == 12 for item in hidden), hidden

    def test_selecting_lights_the_chip_and_the_tick(self, clean):
        clean.evaluate("() => setView('step-2')")
        clean.evaluate("() => setAllSelected(false)")
        clean.click(".chip:nth-child(1)")
        clean.click(".chip:nth-child(2)")
        shown = clean.evaluate("""() => [...document.querySelectorAll('.chip')].map((chip) => {
            const tick = chip.querySelector('.chip__check .i');
            const box = chip.querySelector('.chip__check');
            return {pressed: chip.getAttribute('aria-pressed'),
                    opacity: getComputedStyle(tick).opacity,
                    box: getComputedStyle(box).backgroundColor,
                    border: getComputedStyle(chip).borderTopColor};
        })""")
        assert [item["pressed"] for item in shown] == ["true", "true", "false", "false"], shown
        assert [item["opacity"] for item in shown] == ["1", "1", "0", "0"], shown
        assert shown[0]["box"] == shown[1]["box"] != shown[2]["box"], shown

    def test_the_count_matches_the_ticks(self, clean):
        clean.evaluate("() => setView('step-2')")
        clean.evaluate("() => setAllSelected(false)")
        clean.click(".chip:nth-child(1)")
        clean.click(".chip:nth-child(3)")
        measured = clean.evaluate("""() => ({
            count: document.getElementById('c-count').textContent,
            pressed: document.querySelectorAll('.chip[aria-pressed="true"]').length,
            ticks: [...document.querySelectorAll('.chip__check .i')]
                     .filter((t) => getComputedStyle(t).opacity === '1').length,
            selected: S.selected.size,
        })""")
        assert measured["pressed"] == measured["ticks"] == measured["selected"] == 2, measured
        assert measured["count"] == "2 de 4 selecionadas", measured

    def test_select_all_and_none_agree_with_the_count(self, clean):
        clean.evaluate("() => setView('step-2')")
        clean.click("#c-all")
        on = clean.evaluate("""() => ({
            count: document.getElementById('c-count').textContent,
            pressed: document.querySelectorAll('.chip[aria-pressed="true"]').length})""")
        assert on == {"count": "4 de 4 selecionadas", "pressed": 4}, on
        clean.click("#c-none")
        off = clean.evaluate("""() => ({
            count: document.getElementById('c-count').textContent,
            pressed: document.querySelectorAll('.chip[aria-pressed="true"]').length})""")
        assert off == {"count": "0 de 4 selecionadas", "pressed": 0}, off

    def test_a_numeric_course_id_still_lights_up(self, clean):
        """The bridge sends a string today; a number must not silently break the match."""
        clean.evaluate("""() => {
            S.state.courses = [{id: 42, name: 'Numeric', label: 'Numeric', class: '', new: 0}];
            S.selected.clear();
            render(S.state);
            setView('step-2');
        }""")
        clean.click(".chip")
        measured = clean.evaluate("""() => ({
            pressed: document.querySelector('.chip').getAttribute('aria-pressed'),
            count: document.getElementById('c-count').textContent,
            selected: [...S.selected]})""")
        assert measured["pressed"] == "true", measured
        assert measured["count"] == "1 de 1 selecionadas", measured
        assert measured["selected"] == ["42"], measured

    def test_a_rerender_keeps_the_selection_in_step(self, clean):
        clean.evaluate("() => setView('step-2')")
        clean.evaluate("() => setAllSelected(false)")
        clean.click(".chip:nth-child(2)")
        clean.evaluate("() => render(S.state)")
        measured = clean.evaluate("""() => ({
            pressed: [...document.querySelectorAll('.chip')].map((c) => c.getAttribute('aria-pressed')),
            count: document.getElementById('c-count').textContent})""")
        assert measured["pressed"] == ["false", "true", "false", "false"], measured
        assert measured["count"] == "1 de 4 selecionadas", measured
