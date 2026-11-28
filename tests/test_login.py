"""The login performed on the user's behalf, tested without a server or real credentials.

Uses page.set_content() so there is nothing to wait on: a form shaped like the IdP's, plus a submit
handler that records what was typed. Proves the selectors, the fill and the submit - and that the
credentials are not left behind.

Converted from moodle-tests/test_login.py; the assertions are unchanged.
"""
from __future__ import annotations

import http.server
from urllib.parse import quote
import threading

import pytest

from conftest import chromium_launchopts

from moodle_hermes.engine import pull

# The four browser tests below carry `pytest.mark.browser` one by one, not on the module: the
# no-console regressions at the end need no browser and MUST run in the plain suite. A module-level
# mark silently deselected them under `-m "not browser"` (28/11/2026).

# A credential-shaped pair that is obviously fake. It exists to be typed once and forgotten.
USER = "aluno@example.invalid"
PASSWORD = "segredo-de-teste-nao-real"

IDP = """<html><body>
<h1>You are about to access the service: elearning.example.invalid</h1>
<form id="f" method="post" action="/idp/login">
  <label>E-Mail <input type="text" name="j_username" autocomplete="username"></label>
  <label>Password <input type="password" name="j_password"></label>
  <button type="submit">Login</button>
</form>
<script>
  document.getElementById('f').addEventListener('submit', function (e) {
    e.preventDefault();
    window.__posted = {user: this.j_username.value, pass: this.j_password.value};
  });
</script></body></html>"""

NO_FORM = "<html><body><p>Dashboard</p><a href='/logout'>Sair</a></body></html>"

IDP_PLAIN = """<html><body>
<form id="f" method="post" action="/idp/login">
  <label>E-Mail <input type="text" name="j_username"></label>
  <label>Password <input type="password" name="j_password"></label>
  <button type="submit">Login</button>
</form></body></html>"""


@pytest.mark.browser
def test_credentials_are_typed_into_the_idp_form():
    from playwright.sync_api import sync_playwright

    with sync_playwright() as p:
        browser = p.chromium.launch(**chromium_launchopts())
        page = browser.new_page()
        page.set_content(IDP)

        assert pull.login_with_credentials(page, USER, PASSWORD, timeout_ms=5000) is True
        assert page.evaluate("() => window.__posted || null") == {"user": USER, "pass": PASSWORD}

        browser.close()


@pytest.mark.browser
def test_no_form_on_the_page_returns_false():
    """The app then falls back to the user signing in by hand, which must always work."""
    from playwright.sync_api import sync_playwright

    with sync_playwright() as p:
        browser = p.chromium.launch(**chromium_launchopts())
        page = browser.new_page()
        page.set_content(NO_FORM)

        assert pull.login_with_credentials(page, USER, PASSWORD, timeout_ms=1200) is False

        browser.close()


@pytest.mark.browser
def test_a_real_submit_and_navigation_still_reports_true():
    submits: list[str] = []

    class FormServer(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            body = IDP_PLAIN.encode()
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def do_POST(self):
            length = int(self.headers.get("Content-Length") or 0)
            submits.append(self.rfile.read(length).decode())
            self.send_response(302)
            self.send_header("Location", "/my/courses.php")
            self.end_headers()

        def log_message(self, *a):
            pass

    from playwright.sync_api import sync_playwright

    with http.server.ThreadingHTTPServer(("127.0.0.1", 0), FormServer) as srv:
        port = srv.server_address[1]
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        with sync_playwright() as p:
            browser = p.chromium.launch(**chromium_launchopts())
            page = browser.new_page()
            page.goto(f"http://127.0.0.1:{port}/idp/profile/SAML2/Redirect/SSO")

            assert pull.login_with_credentials(page, USER, PASSWORD, timeout_ms=5000) is True
            assert submits, "the form was not posted"
            # a POST body is url-encoded: the e-mail arrives as aluno%40example.invalid
            assert quote(USER, safe="") in submits[0], submits[0]

            browser.close()
        srv.shutdown()


@pytest.mark.browser
def test_passwords_are_never_written_to_the_profile(tmp_path, capsys):
    """§3E-1: the typed password exists for one call and is not printed or persisted."""
    from playwright.sync_api import sync_playwright

    with sync_playwright() as p:
        browser = p.chromium.launch(**chromium_launchopts())
        page = browser.new_page()
        page.set_content(IDP)
        pull.login_with_credentials(page, USER, PASSWORD, timeout_ms=5000)
        browser.close()

    printed = capsys.readouterr()
    assert PASSWORD not in printed.out and PASSWORD not in printed.err
    for path in tmp_path.rglob("*"):
        if path.is_file():
            assert PASSWORD.encode() not in path.read_bytes(), path


# --- the `--windowed` crash, and the session the app has to carry across runs ------------------
#
# In a packaged `--windowed` Windows .exe `sys.stdin is None`, so `input()` raises
# `RuntimeError: lost sys.stdin`. The engine reached it from cmd_sync and cmd_courses, which is how
# the app showed a Python class name in its banner and a sync that "failed" with no reason
# (28/11/2026). These tests need no browser: the whole point is the seam BEFORE the browser.

class _NoBrowserPlaywright:
    """A `sync_playwright()` stand-in that fails loudly if a real browser were ever reached.

    `cmd_sync` opens the context first; a run that must refuse before touching a browser has to
    refuse before this. So every attribute raises, and `__enter__` returns a context whose
    `chromium` raises too.
    """

    def __init__(self, *, ctx=None):
        self.ctx = ctx
        self.opened = False

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def __call__(self):
        return self

    class _Chromium:
        def launch_persistent_context(self, *a, **k):
            raise AssertionError("a run with no session must not launch a browser")

    chromium = _Chromium()


class _RecordingContext:
    """A context that records cookies/add_cookies, so the session plumbing can be asserted."""

    def __init__(self, cookie_jar=None):
        self.jar = list(cookie_jar or [])
        self.added: list[dict] = []
        self.closed = False
        self.pages: list = []

    def cookies(self):
        return list(self.jar)

    def add_cookies(self, items):
        self.added.extend(items)
        self.jar.extend(items)

    def clear_cookies(self):
        self.jar.clear()
        self.added.clear()

    def close(self):
        self.closed = True

    def new_page(self):
        page = object()
        self.pages.append(page)
        return page


def test_cmd_sync_with_no_stdin_returns_2_instead_of_raising(monkeypatch, tmp_path):
    """The exact crash: `sys.stdin = None` and no session, with no login_cb to rescue it."""
    cfg = __import__("moodle_hermes.config", fromlist=["defaults"]).defaults()
    pull.configure(cfg=cfg, uni_root=tmp_path, profile=tmp_path.parent / "profile")
    pull.reset_cancel()
    monkeypatch.setattr(pull.sys, "stdin", None)
    monkeypatch.setattr(pull, "open_context", lambda p, headless: _RecordingContext())
    monkeypatch.setattr(pull, "find_base", lambda page, year=None: "https://x.invalid/2627")
    monkeypatch.setattr(pull, "goto", lambda page, url, tries=2: type("R", (), {"status": 200})())
    monkeypatch.setattr(pull, "is_logged_in", lambda page, resp=None: False)

    code = pull.cmd_sync(_NoBrowserPlaywright())
    assert code == 2, code


def test_cmd_sync_non_interactive_never_prompts_even_with_a_tty(monkeypatch, tmp_path):
    """`non_interactive=True` is the app's contract: a console elsewhere does not change it."""
    cfg = __import__("moodle_hermes.config", fromlist=["defaults"]).defaults()
    pull.configure(cfg=cfg, uni_root=tmp_path, profile=tmp_path.parent / "profile")
    pull.reset_cancel()
    called: list[str] = []
    monkeypatch.setattr(pull.sys, "stdin", None)
    monkeypatch.setattr(pull, "stdin_available", lambda stream=None: True)
    monkeypatch.setattr("builtins.input", lambda *a: called.append("input") or "")
    monkeypatch.setattr(pull, "open_context", lambda p, headless: _RecordingContext())
    monkeypatch.setattr(pull, "find_base", lambda page, year=None: "https://x.invalid/2627")
    monkeypatch.setattr(pull, "goto", lambda page, url, tries=2: type("R", (), {"status": 200})())
    monkeypatch.setattr(pull, "is_logged_in", lambda page, resp=None: False)

    assert pull.cmd_sync(_NoBrowserPlaywright(), non_interactive=True) == 2
    assert called == [], "input() was called in a non-interactive run"


def test_cmd_courses_with_no_stdin_returns_2_cleanly(monkeypatch, tmp_path, capsys):
    """`cmd_courses` is the headless path the page uses; the same rule applies to it."""
    cfg = __import__("moodle_hermes.config", fromlist=["defaults"]).defaults()
    pull.configure(cfg=cfg, uni_root=tmp_path, profile=tmp_path.parent / "profile")
    pull.reset_cancel()
    ctx = _RecordingContext()
    monkeypatch.setattr(pull.sys, "stdin", None)
    monkeypatch.setattr(pull, "open_context", lambda p, headless: ctx)
    monkeypatch.setattr(pull, "find_base", lambda page, year=None: "https://x.invalid/2627")
    monkeypatch.setattr(pull, "goto", lambda page, url, tries=2: type("R", (), {"status": 200})())
    monkeypatch.setattr(pull, "is_logged_in", lambda page, resp=None: False)

    assert pull.cmd_courses(_NoBrowserPlaywright()) == 2
    assert ctx.closed is True, "the context must be closed even on the refusal path"
    out = capsys.readouterr()
    assert "lost sys.stdin" not in out.out + out.err


def test_cmd_courses_injects_the_cookies_it_was_given(monkeypatch, tmp_path):
    """The session captured at login is replayed into the next headless run, host-filtered."""
    cfg = __import__("moodle_hermes.config", fromlist=["defaults"]).defaults()
    # The default config names no real institution, so the test names its own host and proves the
    # cookie filter follows the CONFIG rather than a literal domain.
    cfg["moodle"]["base_url"] = "https://moodle.example.edu"
    cfg["moodle"]["idp_hosts"] = ["sso.example.edu"]
    pull.configure(cfg=cfg, uni_root=tmp_path, profile=tmp_path.parent / "profile")
    pull.reset_cancel()
    ctx = _RecordingContext()
    monkeypatch.setattr(pull, "open_context", lambda p, headless: ctx)
    monkeypatch.setattr(pull, "find_base", lambda page, year=None: "https://moodle.example.edu/2627")
    monkeypatch.setattr(pull, "goto", lambda page, url, tries=2: type("R", (), {"status": 200})())
    monkeypatch.setattr(pull, "is_logged_in", lambda page, resp=None: False)

    cookies = [{"name": "MoodleSession", "value": "v", "domain": "moodle.example.edu", "path": "/"},
               {"name": "other", "value": "v", "domain": "evil.example", "path": "/"}]
    pull.cmd_courses(_NoBrowserPlaywright(), non_interactive=True, cookies=cookies)
    assert [c["name"] for c in ctx.added] == ["MoodleSession"], ctx.added


def test_cmd_login_with_no_stdin_is_2_and_closes_the_window(monkeypatch, tmp_path, capsys):
    """`login` is the other prompt the CLI has; a window with no console must not hang on input()."""
    cfg = __import__("moodle_hermes.config", fromlist=["defaults"]).defaults()
    pull.configure(cfg=cfg, uni_root=tmp_path, profile=tmp_path.parent / "profile")
    pull.reset_cancel()
    ctx = _RecordingContext()
    ctx.new_page = lambda: _PageForLogin()
    monkeypatch.setattr(pull.sys, "stdin", None)
    monkeypatch.setattr(pull, "open_context", lambda p, headless: ctx)
    monkeypatch.setattr(pull, "find_base", lambda page, year=None: "https://x.invalid/2627")
    monkeypatch.setattr(pull, "goto", lambda page, url, tries=2: type("R", (), {"status": 200})())

    assert pull.cmd_login(_NoBrowserPlaywright()) == 2
    assert ctx.closed is True
    assert "lost sys.stdin" not in capsys.readouterr().out


class _PageForLogin:
    def title(self):
        return "Moodle"

    url = "https://x.invalid/2627/"


def test_a_guest_page_with_a_login_link_and_course_links_is_not_a_session(monkeypatch):
    """The session drop in one assertion: guest pages carry course links too.

    This is the pure-Python statement of the rule `pull.is_logged_in` now enforces; the browser
    version of the same page is in tests/test_sync.py.
    """
    monkeypatch.setattr(pull, "MOODLE", "https://elearning.example.invalid")

    class GuestPage:
        url = "https://elearning.example.invalid/2627/my/"

        def locator(self, selector):
            counts = {
                'input[name="username"], input#username, #id_username': 0,
                'a[href*="logout"]': 0,
                '[data-region="usermenu"] .usermenu': 0,
                ".usermenu": 0,
                'a[href*="/user/profile.php"]': 0,
                'a[href*="/login/index.php"], a[href*="/login/"]': 1,
                'a[href*="/course/view.php"]': 7,
            }

            class _Loc:
                def count(self):
                    return counts.get(selector, 0)

            return _Loc()

    assert pull.is_logged_in(GuestPage()) is False

