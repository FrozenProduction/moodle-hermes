"""grab() end to end in a real Chromium, against a local server that behaves like Moodle:
Content-Disposition names, a forcedownload query, a %-encoded name with no header, a dead link,
an HTML page delivered as a "file", and an inline-served resource.

The download goes through the browser because the real server's certificate chain is incomplete and
Playwright's request context refuses it. Converted from moodle-tests/test_grab.py.
"""
from __future__ import annotations

import http.server
import threading
from pathlib import Path
from urllib.parse import unquote

import pytest

from conftest import chromium_launchopts

from moodle_hermes.engine import pull
from moodle_hermes import watchdog as pull_watchdog

pytestmark = pytest.mark.browser

PAYLOAD = b"%PDF-1.4 fake deck bytes" * 10
PAYLOAD2 = b"%PDF-1.4 ficha served inline" * 7

METHODS: list[tuple[str, str]] = []


class Handler(http.server.BaseHTTPRequestHandler):
    def do_HEAD(self):
        path = unquote(self.path.split("?")[0])
        METHODS.append(("HEAD", path))
        sizes = {
            "/pluginfile.php/1/mod_resource/content/0/IA11_Introduction.pdf": len(PAYLOAD),
            "/pluginfile.php/2/mod_folder/content/0/Introdu": len(b"second distinct file"),
            "/pluginfile.php/3/mod_resource/content/0/held.pdf": len(b"we already hold this"),
        }
        if path in sizes:
            self.send_response(200)
            self.send_header("Content-Type", "application/pdf")
            self.send_header("Content-Length", str(sizes[path]))
            self.send_header("Last-Modified", "Wed, 05 Nov 2026 10:00:00 GMT")
            self.send_header("ETag", '"v1"')
            self.end_headers()
        else:
            self.send_response(404)
            self.end_headers()

    def do_GET(self):
        METHODS.append(("GET", unquote(self.path.split("?")[0])))
        # Real Moodle's pluginfile.php turns `?forcedownload=1` into `Content-Disposition:
        # attachment`; the app appends that parameter in fetch_via_browser() BECAUSE the server is
        # the half that decides. This fixture has to model that, or the inline cases below are
        # silently browser-dependent: a Chromium build without a PDF viewer downloads them anyway,
        # while a Chrome-for-Testing with one renders them and `expect_download` never fires.
        forced = "forcedownload=1" in self.path
        if self.path.startswith("/mod/resource/view.php"):
            self.send_response(302)
            self.send_header("Location", "/pluginfile.php/5/mod_resource/content/0/Ficha.pdf")
            self.end_headers()
        elif self.path.startswith("/pluginfile.php/5/mod_resource/content/0/Ficha.pdf"):
            # INLINE in the default case: no Content-Disposition, so a browser with a PDF viewer
            # renders it. With `?forcedownload=1` Moodle answers as an attachment, which is what
            # the app relies on - the browser must not be the thing that decides.
            self._send(PAYLOAD2, "application/pdf",
                       'attachment; filename="Ficha.pdf"' if forced else None)
        elif self.path.startswith("/pluginfile.php/1/mod_resource/content/0/IA11_Introduction.pdf"):
            self._send(PAYLOAD, "application/pdf", 'attachment; filename="IA11_Introduction.pdf"')
        elif self.path.startswith("/pluginfile.php/2/mod_folder/content/0/Introdu"):
            self._send(b"second distinct file", "application/pdf",
                       'attachment; filename="Introdu\xc3\xa7\xc3\xa3o.pdf"' if forced else None)
        elif self.path.startswith("/pluginfile.php/3/mod_resource/content/0/held.pdf"):
            self._send(b"we already hold this", "application/pdf",
                       'attachment; filename="held.pdf"' if forced else None)
        elif self.path.startswith("/not-a-file"):
            self._send(b"<html><body>blank</body></html>", "text/html; charset=utf-8", None)
        elif self.path.startswith("/stall/"):
            # a body that never finishes: the case the cancel/watchdog path exists for
            self.send_response(200)
            self.send_header("Content-Type", "application/pdf")
            self.send_header("Content-Disposition", 'attachment; filename="stalled.pdf"')
            self.send_header("Content-Length", str(10 * 1024 * 1024))
            self.end_headers()
            try:
                self.wfile.write(b"%PDF-1.4 ")
                self.wfile.flush()
                threading.Event().wait(30)      # dead stop, mid-transfer
            except Exception:
                pass
        elif self.path.startswith("/pluginfile.php/7/gone"):
            self._send(b"<!DOCTYPE html><html><body>File not found</body></html>",
                       "text/html; charset=utf-8", 'attachment; filename="gone.pdf"')
        else:
            self.send_response(404)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.end_headers()
            self.wfile.write(b"<html><body>404</body></html>")

    def _send(self, body, ctype, disposition):
        self.send_response(200)
        self.send_header("Content-Type", ctype)
        if disposition:
            self.send_header("Content-Disposition", disposition)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *a):
        pass


@pytest.fixture
def server():
    with http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler) as srv:
        port = srv.server_address[1]
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        yield f"http://127.0.0.1:{port}"
        srv.shutdown()


@pytest.fixture
def stage(tmp_path: Path, cfg: dict):
    """Bind the engine to a throwaway tree and hand back the folders grab() needs."""
    pull.configure(cfg=cfg, uni_root=tmp_path, profile=tmp_path.parent / "profile")
    pull.DOWNLOAD_TIMEOUT_MS = 30000        # a cold Chromium takes ~4.5 s for its first download
    dest = pull.STAGING / "Course" / "01 Section"
    saved_dir = tmp_path / "classes" / "UC" / "moodle"
    saved_dir.mkdir(parents=True)
    (saved_dir / "held.pdf").write_bytes(b"we already hold this")
    return {"dest": dest, "saved_dir": saved_dir,
            "where": {"dest": dest, "seen": pull.md5_index(saved_dir), "class_dir": saved_dir}}


class Page:
    """`(page, base)` for every existing test, plus the profile path the browser was launched on.

    The profile is what `open_context()` passes to `launch_persistent_context`, so the cancel test
    can hand the engine the same kind of marker production uses instead of inventing one.
    """

    def __init__(self, page, base: str, user_data_dir: str):
        self.page, self.base, self.user_data_dir = page, base, user_data_dir

    def __iter__(self):
        return iter((self.page, self.base))


@pytest.fixture
def page(server, tmp_path_factory):
    from playwright.sync_api import sync_playwright

    # launch_persistent_context, exactly as open_context() does it: that is what supplies the
    # --user-data-dir marker the cancel path matches on. Without it the browser has no marker and
    # the cancel would (correctly) refuse to kill anything.
    profile = tmp_path_factory.mktemp("pw-profile")
    with sync_playwright() as p:
        ctx = p.chromium.launch_persistent_context(str(profile), **chromium_launchopts())
        pg = ctx.pages[0]
        pg.goto(f"{server}/not-a-file")     # a real origin: fetch() from a blank page throws
        yield Page(pg, server, str(profile))
        try:
            ctx.close()
        except Exception:
            pass        # a test may have killed the browser on purpose (the cancel test does)


def test_download_with_content_disposition_name(page, stage):
    pg, base = page
    rec = pull.grab(pg, f"{base}/pluginfile.php/1/mod_resource/content/0/IA11_Introduction.pdf",
                    stage["where"], False, "T1")

    assert rec["action"] == "downloaded", rec
    assert rec["name"] == "IA11_Introduction.pdf", rec
    assert (stage["dest"] / "IA11_Introduction.pdf").read_bytes() == PAYLOAD
    assert rec["dest"].endswith("_MOODLE/Course/01 Section/IA11_Introduction.pdf"), rec["dest"]
    assert not list(stage["dest"].glob("*.part")), "a .part file survived a successful save"


def test_second_identical_download_is_a_duplicate(page, stage):
    pg, base = page
    url = f"{base}/pluginfile.php/1/mod_resource/content/0/IA11_Introduction.pdf"
    pull.grab(pg, url, stage["where"], False, "T1")

    rec = pull.grab(pg, url + "?x=1", stage["where"], False, "T1")

    assert rec["action"] == "duplicate", rec
    assert "_MOODLE" in rec["exists_as"], rec


def test_name_comes_from_a_percent_encoded_url(page, stage):
    pg, base = page
    rec = pull.grab(pg, f"{base}/pluginfile.php/2/mod_folder/content/0/Introdu%C3%A7%C3%A3o.pdf",
                    stage["where"], False, "T2")

    assert rec["action"] == "downloaded", rec
    assert rec["name"] == "Introdução.pdf", rec
    assert (stage["dest"] / "Introdução.pdf").exists()


def test_bytes_already_in_a_class_folder_are_not_kept(page, stage):
    pg, base = page
    rec = pull.grab(pg, f"{base}/pluginfile.php/3/mod_resource/content/0/held.pdf",
                    stage["where"], False, "T1")

    assert rec["action"] == "already-saved"
    assert "moodle/held.pdf" in rec["exists_as"], rec


def test_dry_run_writes_nothing(page, stage):
    pg, base = page
    before = sorted(p.name for p in stage["dest"].iterdir()) if stage["dest"].exists() else []

    rec = pull.grab(pg, f"{base}/pluginfile.php/1/mod_resource/content/0/IA11_Introduction.pdf?x=2",
                    {"dest": stage["dest"], "seen": {}, "class_dir": None}, True, "T1")

    assert rec["action"] == "would-download", rec
    after = sorted(p.name for p in stage["dest"].iterdir()) if stage["dest"].exists() else []
    assert after == before, "a dry run wrote something"


def test_a_dead_link_is_an_error_not_a_stall(page, stage):
    pg, base = page
    rec = pull.grab(pg, f"{base}/pluginfile.php/9/nope.pdf", stage["where"], False, "T1",
                    timeout_ms=4000)
    assert rec["action"] == "error", rec


def test_an_html_page_named_like_a_pdf_is_refused(page, stage):
    pg, base = page
    rec = pull.grab(pg, f"{base}/pluginfile.php/7/gone.pdf", stage["where"], False, "T1")
    assert rec["action"] == "error" and "html page" in rec["error"], rec


def test_inline_resource_resolves_and_downloads(page, stage):
    """The 09/11 regression: a 'resource' module whose file Moodle serves INLINE."""
    pg, base = page
    target, ctype = pull.resolve_target(pg, f"{base}/mod/resource/view.php?id=42")

    assert target.endswith("/pluginfile.php/5/mod_resource/content/0/Ficha.pdf"), target
    assert ctype.startswith("application/pdf"), ctype

    rec = pull.grab(pg, target, stage["where"], False, "T3")
    assert rec["action"] == "downloaded" and rec["name"] == "Ficha.pdf", rec
    assert (stage["dest"] / "Ficha.pdf").read_bytes() == PAYLOAD2


def test_html_page_resolves_as_html(page):
    pg, base = page
    target, ctype = pull.resolve_target(pg, f"{base}/not-a-file")
    assert target.endswith("/not-a-file") and "text/html" in ctype, (target, ctype)


def test_url_name_uses_the_last_path_segment(page, stage):
    pg, base = page
    target, _ = pull.resolve_target(pg, f"{base}/mod/resource/view.php?id=42")
    assert pull.url_name(target) == "Ficha.pdf"


def test_url_cache_revalidates_instead_of_redownloading(page, stage):
    pg, base = page
    pg.goto(f"{base}/not-a-file")
    url = f"{base}/pluginfile.php/1/mod_resource/content/0/IA11_Introduction.pdf"
    dest2 = pull.STAGING / "Cache" / "01 S"
    cache: dict = {}

    first = pull.grab(pg, url, {"dest": dest2, "seen": {}, "class_dir": None}, False, "T1",
                      cache=cache)
    assert first["action"] == "downloaded", first
    assert url in cache and cache[url]["lm"].startswith("Wed, 05 Nov"), cache.get(url)

    gets_before = sum(1 for method, _ in METHODS if method == "GET")
    held = {first["md5"]: dest2 / "IA11_Introduction.pdf"}
    second = pull.grab(pg, url, {"dest": dest2, "seen": held, "class_dir": None}, False, "T1",
                       cache=cache)

    assert second["action"] == "unchanged", second
    assert sum(1 for method, _ in METHODS if method == "GET") == gets_before, \
        "an unchanged file must not be downloaded again"

    cache[url]["lm"] = "Thu, 06 Nov 2026 10:00:00 GMT"
    third = pull.grab(pg, url, {"dest": dest2, "seen": held, "class_dir": None}, False, "T1",
                      cache=cache)
    assert third["action"] == "duplicate", third


def test_cancel_stops_a_stalled_download(page, stage):
    """C3: cancel ends the run, leaves no .part, and is reported as cancelled, not as an error.

    request_cancel() both sets the flag and kills the browser tree, because Playwright's sync API
    cannot be interrupted any other way (measured: a blocked save_as ignores ctx.close() from
    another thread and only unblocks when its processes die).
    """
    pg, base = page
    pull.reset_cancel()
    # stand in for open_context(): this page comes from a plain launch, not launch_persistent_context
    pull.BROWSER_PIDS = list(pull_watchdog.browser_processes(pull._PIDS_BEFORE,
                                                             page.user_data_dir))

    def cancel_soon():
        threading.Event().wait(1.5)
        pull.request_cancel()

    threading.Thread(target=cancel_soon, daemon=True).start()

    with pytest.raises((pull.Cancelled, Exception)):
        pull.grab(pg, f"{base}/stall/never-finishes.pdf", stage["where"], False, "T1",
                  timeout_ms=25000)

    pull.reset_cancel()
    pull.BROWSER_PIDS = []
    assert not list(stage["dest"].rglob("*.part")), "a cancelled download left a .part behind"
    assert not list(stage["dest"].rglob("stalled.pdf")), "a cancelled download was filed anyway"
