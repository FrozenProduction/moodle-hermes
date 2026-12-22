"""sync_course() against a fake Moodle shaped like Boost: li.section, .sectionname, a course-index
drawer repeating every activity, pluginfile links on mod pages, a mod/url page, a deck the teacher
revised, and one file we already hold.

Proves the two rules that matter: NOTHING is written outside _INBOX, and a file we already have
under any name is not fetched again. Real Chromium, real HTTP, real files.

Converted from moodle-tests/test_sync.py. Two deliberate changes:

  * the fixture now carries a logout link. Real Boost pages always do, and is_logged_in() was
    hardened on 07/11 to require a positive signal (a logout link or course links). The old fixture
    had neither, so it read as "signed out" and sync_course() correctly declined to read anything.
    The test was already failing for that reason before this refactor: this is a fixture repair,
    not a behaviour change.
  * the engine is bound through configure() instead of assigning module globals, and the "our own
    host" expectations derive from MOODLE instead of a literal university domain.
"""
from __future__ import annotations

import http.server
import json
import threading

import pytest

from conftest import chromium_launchopts

from moodle_hermes.engine import pull

pytestmark = pytest.mark.browser

DECK_NEW = b"%PDF-1.4 revised deck" * 20
ALREADY = b"already here"
FOLDER_A = b"folder deck A"
FOLDER_B = b"analise"

COURSE = """<html><body>
<a href="/login/logout.php?sesskey=fake">Sair</a>
<nav class="coursedrawer">
  <a href="/mod/resource/view.php?id=11">drawer IA11</a>
  <a href="/mod/folder/view.php?id=12">drawer folder</a>
  <a href="/mod/url/view.php?id=13">drawer colab</a>
</nav>
<ul class="topics">
 <li class="section main" id="section-1"><h3 class="sectionname">T1 - Introduction</h3>
   <ul><li class="activity"><a href="/mod/resource/view.php?id=11">Slides</a></li>
       <li class="activity"><a href="/mod/folder/view.php?id=12">Material</a></li></ul></li>
 <li class="section main" id="section-2"><h3 class="sectionname">T2 - Search</h3>
   <div class="summary"><p>ETL - Material de Apoio. ETL Books (password: FakeFold3r-2026)</p></div>
   <ul><li class="activity"><a href="/mod/url/view.php?id=13">Colab notebook</a></li>
       <li class="activity"><a href="/mod/resource/view.php?id=15">Old deck</a></li>
       <li class="activity"><a href="/mod/page/view.php?id=17">Notebook da aula</a></li>
       <li class="activity"><a href="/mod/forum/view.php?id=18">Duvidas</a></li>
       <li class="activity"><a href="/mod/resource/view.php?id=19">Direct deck</a></li><li class="activity"><a href="/mod/resource/view.php?id=29">Direct deck 2</a></li></ul></li>
 <li class="section main" id="section-0"><h3 class="sectionname">General</h3></li>
</ul></body></html>"""

PAGES = {
    "/mod/resource/view.php?id=11":
        '<html><body><a href="/pluginfile.php/1/mod_resource/content/0/IA11_Introduction.pdf?forcedownload=1">Download</a></body></html>',
    "/mod/folder/view.php?id=12":
        '<html><body>'
        '<img src="/pluginfile.php/9/user/icon/abcde/f1">'
        '<a href="/pluginfile.php/2/mod_folder/content/0/Deck%20A.pdf?forcedownload=1">Deck A</a>'
        '<a href="/pluginfile.php/2/mod_folder/content/0/An%C3%A1lise.pdf?forcedownload=1">Analise</a>'
        '</body></html>',
    "/mod/url/view.php?id=13":
        '<html><body><a href="https://docs.google.com/presentation/d/ABC/htmlpresent">Deck on Slides</a>'
        '<a href="https://elearning.example.invalid/login">login</a></body></html>',
    "/mod/resource/view.php?id=15":
        '<html><head><title>Old deck</title></head><body>'
        '<img src="/pluginfile.php/3/mod_resource/content/0/already-have.pdf?forcedownload=1"></body></html>',
    # a Page whose only content is a LINK: nothing to download, but it is still material
    "/mod/page/view.php?id=17":
        '<html><head><title>Notebook da aula</title></head><body>'
        '<h1 class="page-header-headings">Notebook da aula</h1>'
        '<div class="no-overflow"><p>Corre o notebook aqui: '
        '<a href="https://colab.research.google.com/drive/XYZ?usp=sharing">Colab</a></p></div>'
        '<a href="https://elearning.example.invalid/mod/page/view.php?id=17">moodle link</a></body></html>',
    "/mod/forum/view.php?id=18":
        '<html><head><title>Duvidas</title></head><body>'
        '<h1 class="page-header-headings">Duvidas</h1><p>Sem topicos.</p></body></html>',
}

# The real page ships skeleton cards and fills them from JS (data-region="courses-view",
# data-totalcoursecount). Reading it too early is the bug this test exists to catch.
DASHBOARD = """<html><head><title>My courses | Moodle</title></head><body>
<a href="/course/view.php?id=2">Introducao ao Moodle</a>
<div data-region="courses-view" data-totalcoursecount="5" data-paging="12">
  <div data-region="course-view-content">
    <div data-region="loading-placeholder-content">loading</div>
  </div>
</div>
<script>
setTimeout(function () {
  document.querySelector('[data-region="course-view-content"]').innerHTML =
    '<ul class="courses">' +
    '<li class="coursebox"><a href="/course/view.php?id=21"><img src="i.png"></a>' +
      '<h3 class="coursename"><a href="/course/view.php?id=21">ALG - Algorithms 26-27</a></h3></li>' +
    '<li class="coursebox"><a href="/course/view.php?id=22"><img src="i.png"></a>' +
      '<h3 class="coursename"><a href="/course/view.php?id=22">ISI - Integracao de Sistemas 26-27</a></h3></li>' +
    '<li class="coursebox"><a href="/course/view.php?id=23"><img src="i.png"></a>' +
      '<div class="course-title">NET - Computer Networks</div></li>' +
    '<li class="coursebox"><a href="/course/view.php?id=24" title="PA - Projeto Aplicado 26-27"><img src="i.png"></a></li>' +
    '<li class="coursebox"><a href="/course/view.php?id=25"><img src="i.png"></a></li>' +
    '</ul>';
}, 1500);
</script></body></html>"""



SEEN: list[str] = []

FILES = {
    "/pluginfile.php/4/mod_resource/content/0/Direct.pdf": (b"direct file bytes", "Direct.pdf"),
    "/pluginfile.php/6/mod_resource/content/0/Direct2.pdf": (b"second direct bytes", "Direct2.pdf"),
    "/pluginfile.php/1/mod_resource/content/0/IA11_Introduction.pdf": (DECK_NEW, "IA11_Introduction.pdf"),
    "/pluginfile.php/2/mod_folder/content/0/Deck A.pdf": (FOLDER_A, "Deck A.pdf"),
    "/pluginfile.php/2/mod_folder/content/0/Análise.pdf": (FOLDER_B, "Análise.pdf"),
    "/pluginfile.php/3/mod_resource/content/0/already-have.pdf": (ALREADY, "already-have.pdf"),
}


class Handler(http.server.BaseHTTPRequestHandler):
    def do_GET(self):
        from urllib.parse import unquote
        path, _, query = self.path.partition("?")
        path = unquote(path)
        key = path + ("?" + query if query else "")
        SEEN.append(key)
        if path.startswith("/pluginfile.php/9/user/icon/"):
            self._send(b"\x89PNG fake avatar", "image/png")
        elif path == "/mod/resource/view.php" and query == "id=19":
            self.send_response(302)
            self.send_header("Location", "/pluginfile.php/4/mod_resource/content/0/Direct.pdf")
            self.end_headers()
        elif path == "/mod/resource/view.php" and query == "id=29":
            self.send_response(302)
            self.send_header("Location", "/pluginfile.php/6/mod_resource/content/0/Direct2.pdf")
            self.end_headers()
        elif path in FILES:
            body, name = FILES[path]
            self._send(body, "application/pdf", f'attachment; filename="{name}"')
        elif key in PAGES:
            html = PAGES[key].replace("https://elearning.example.invalid", pull.MOODLE)
            self._send(html.encode(), "text/html; charset=utf-8")
        elif path == "/login/index.php":
            self._send(('<html><body><form method="post"><input type="text" name="username">'
                        '<input type="password" name="password"></form>'
                        '<a href="/course/view.php?id=1">Introducao ao Moodle</a></body></html>').encode(),
                       "text/html; charset=utf-8")
        elif path == "/my/courses.php":
            self._send(DASHBOARD.encode(), "text/html; charset=utf-8")
        elif path == "/course/view.php":
            self._send(COURSE.encode(), "text/html; charset=utf-8")
        else:
            self.send_response(404)
            self.end_headers()

    def _send(self, body, ctype, disposition=None):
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
def sync_env(tmp_path):
    """A throwaway uni tree with one class folder, the engine bound to it, and a live server."""
    cfg = __import__("moodle_hermes.config", fromlist=["defaults"]).defaults()
    cfg["routing"]["TST"] = "Test Class"
    pull.configure(cfg=cfg, uni_root=tmp_path, profile=tmp_path.parent / "profile")
    pull.reset_cancel()

    class_moodle = tmp_path / "classes" / "Test Class" / "moodle"
    class_moodle.mkdir(parents=True)
    (class_moodle / "IA11_Introduction.pdf").write_bytes(b"OLD DECK")   # the teacher revised this
    (class_moodle / "already-have.pdf").write_bytes(ALREADY)           # we already hold these bytes

    with http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler) as srv:
        port = srv.server_address[1]
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        base = f"http://127.0.0.1:{port}"
        course = {"name": "TST - Test Course", "url": f"{base}/course/view.php?id=2", "class": "TST"}
        yield {"base": base, "course": course, "class_moodle": class_moodle, "uni": tmp_path}
        srv.shutdown()


@pytest.fixture
def browser(sync_env):
    from playwright.sync_api import sync_playwright

    with sync_playwright() as p:
        b = p.chromium.launch(**chromium_launchopts())
        ctx = b.new_context()
        page = ctx.new_page()
        yield page, ctx, b
        try:
            b.close()
        except Exception:
            pass


def _run(page, ctx, sync_env):
    manifest = {"at": "test", "dry_run": False, "base": sync_env["base"],
                "courses": [], "totals": {}}
    return pull.sync_course(page, ctx, sync_env["course"], sync_env["base"], False, None, manifest)


def test_dashboard_cards_render_before_reading(browser, sync_env):
    """The real page ships skeleton cards and fills them from JS; reading too early is the bug."""
    page, _ctx, _b = browser
    links = pull.all_course_links(page, sync_env["base"], verbose=False)
    by_id = {c["url"].rsplit("=", 1)[-1]: c["name"] for c in links}

    assert len(links) == 6, by_id            # 5 block courses + the static id=2 link
    # Read the names the fixture actually ships. These were the real UPCA course codes before the
    # fixture was genericised for publication; the assertion kept the old two letters and silently
    # stopped matching its own HTML - a test that only fails once the browser probe is fixed.
    assert by_id["21"] == "ALG - Algorithms 26-27", by_id
    assert by_id["23"] == "NET - Computer Networks", by_id
    assert by_id["24"].startswith("PA"), by_id
    assert by_id["25"] == "course-25", by_id
    assert all(by_id.values()), by_id
    assert not any("\n" in n for n in by_id.values()), by_id
    assert pull.course_count_shown(page) == 5, pull.course_count_shown(page)


def test_a_login_form_reads_as_signed_out(browser, sync_env):
    """A guest front page lists courses AND shows a login form: it must not read as a session."""
    page, _ctx, b = browser
    lp = b.new_page()          # a fresh page: the download-heavy one is a bad witness here
    lp.goto(f"{sync_env['base']}/login/index.php", wait_until="domcontentloaded")

    assert pull.is_logged_in(lp) is False, "a login form must read as not signed in"

    lp.goto(f"{sync_env['base']}/my/courses.php", wait_until="domcontentloaded")
    assert pull.is_logged_in(lp) is True, "a dashboard with a logout link must read as signed in"
    lp.close()


def test_sync_course_stages_everything_in_the_inbox(browser, sync_env):
    page, ctx, _b = browser
    entry = _run(page, ctx, sync_env)

    assert entry["sections"] == ["T1 - Introduction", "T2 - Search"], entry["sections"]
    assert entry["found"] == 6, entry["found"]
    assert entry["downloaded"] == 4, (entry["downloaded"], entry["files"])
    assert entry["revised"] == 1, entry["revised"]
    assert entry["already_saved"] == 1, entry["already_saved"]
    assert entry["errors"] == 0, [f for f in entry["files"] if f["action"] == "error"]


def test_material_posted_as_a_link_is_recorded(browser, sync_env):
    page, ctx, _b = browser
    entry = _run(page, ctx, sync_env)

    urls = [l["url"] for l in entry["links"]]
    assert any("docs.google" in u for u in urls), urls
    assert any("colab.research.google.com" in u for u in urls), urls
    assert len(urls) == len(set(urls)), urls              # the same link twice is one entry
    assert not any("127.0.0.1" in u for u in urls), urls
    assert not any((pull.MOODLE and pull.MOODLE in u) for u in urls), urls


def test_activity_titles_are_read(browser, sync_env):
    page, ctx, _b = browser
    entry = _run(page, ctx, sync_env)

    types = {a["type"] for a in entry["activities"]}
    assert {"resource", "folder", "url", "page", "forum"} <= types, types

    url_act = next(a for a in entry["activities"] if a["type"] == "url")
    assert url_act["title"] == "Deck on Slides", url_act   # no heading: the label is the name

    page_act = next(a for a in entry["activities"] if a["type"] == "page")
    assert page_act["title"] == "Notebook da aula", page_act
    assert page_act["section"] == "T2 - Search", page_act


def test_a_revised_deck_is_flagged_and_the_class_folder_is_untouched(browser, sync_env):
    page, ctx, _b = browser
    entry = _run(page, ctx, sync_env)
    class_moodle = sync_env["class_moodle"]

    revised = next(f for f in entry["files"] if f["action"] == "revised")
    assert revised["name"] == "IA11_Introduction.pdf", revised
    assert revised["supersedes"].endswith("moodle/IA11_Introduction.pdf"), revised
    assert "01 T1 - Introduction" in revised["dest"], revised["dest"]

    held = next(f for f in entry["files"] if f["action"] == "already-saved")
    assert held["exists_as"].endswith("already-have.pdf"), held

    # the class folder is read-only to the sync: the old deck is untouched, nothing added
    assert sorted(p.name for p in class_moodle.iterdir()) == ["IA11_Introduction.pdf", "already-have.pdf"]
    assert (class_moodle / "IA11_Introduction.pdf").read_bytes() == b"OLD DECK"


def test_staged_tree_layout(browser, sync_env):
    page, ctx, _b = browser
    _run(page, ctx, sync_env)

    staged = sorted(p.relative_to(pull.STAGING).as_posix() for p in pull.STAGING.rglob("*") if p.is_file())

    # both folder files belong to the module's own section (T1): a folder is one activity, so its
    # contents are not split across the sections its name suggests
    assert staged == sorted([
        "TST - Test Course/00-LINKS.md",
        "TST - Test Course/01-TEXTOS.md",
        "TST - Test Course/01 T1 - Introduction/Análise.pdf",
        "TST - Test Course/01 T1 - Introduction/Deck A.pdf",
        "TST - Test Course/01 T1 - Introduction/IA11_Introduction.pdf",
        "TST - Test Course/02 T2 - Search/Direct.pdf",
        "TST - Test Course/02 T2 - Search/Direct2.pdf",
    ]), staged


def test_text_that_is_not_a_file_is_captured(browser, sync_env):
    page, ctx, _b = browser
    _run(page, ctx, sync_env)

    txt = (pull.STAGING / "TST - Test Course/01-TEXTOS.md").read_text(encoding="utf-8")
    assert "FakeFold3r-2026" in txt, txt[:300]               # a password in a section summary
    assert "Corre o notebook aqui" in txt, txt[:300]         # a mod/page body
    assert "Notebook da aula [page]" in txt, txt[:400]


def test_direct_downloads_and_avatars(browser, sync_env):
    page, ctx, _b = browser
    entry = _run(page, ctx, sync_env)

    direct = next(f for f in entry["files"] if f.get("name") == "Direct.pdf")
    assert direct["action"] == "downloaded", direct
    assert any(a.get("direct_download") and a["type"] == "resource" for a in entry["activities"]), \
        [a for a in entry["activities"] if a["type"] == "resource"]

    # ... and the one that comes AFTER a download: the main tab is on a PDF by then, so the probe
    # has to run from its own tab or this second file is silently lost
    d2 = next(f for f in entry["files"] if f.get("name") == "Direct2.pdf")
    assert d2["action"] == "downloaded", d2

    # a teacher avatar is not material: the browser draws it, the sync must never queue it
    assert not any("/user/icon/" in f.get("url", "") for f in entry["files"]), \
        [f["url"] for f in entry["files"] if "user/icon" in f.get("url", "")]

    assert (pull.STAGING / "TST - Test Course/01 T1 - Introduction/IA11_Introduction.pdf"
            ).read_bytes() == DECK_NEW


def test_links_doc_is_written(browser, sync_env):
    page, ctx, _b = browser
    _run(page, ctx, sync_env)

    ldoc = (pull.STAGING / "TST - Test Course/00-LINKS.md").read_text(encoding="utf-8")
    assert "docs.google" in ldoc and "colab.research.google.com" in ldoc, ldoc[:300]
    assert "Notebook da aula" in ldoc and "Duvidas" in ldoc, ldoc[:400]


def test_a_second_run_fetches_nothing_new(browser, sync_env):
    page, ctx, _b = browser
    _run(page, ctx, sync_env)
    second = _run(page, ctx, sync_env)

    assert second["downloaded"] == 0 and second["revised"] == 0, second
    assert second["duplicates"] == 5 and second["already_saved"] == 1, second


def test_manifest_on_disk_mirrors_the_last_run(browser, sync_env):
    page, ctx, _b = browser
    first = _run(page, ctx, sync_env)
    assert pull.SYNC_JSON.exists()

    page2, ctx2 = page, ctx
    second = _run(page2, ctx2, sync_env)
    saved = json.loads(pull.SYNC_JSON.read_text(encoding="utf-8"))

    assert saved["courses"][0]["class"] == "TST", saved["courses"][0]
    assert saved["totals"] == {"found": 6, "downloaded": 0, "revised": 0, "already_saved": 1,
                               "duplicates": 5, "errors": 0, "blind": 0}, saved["totals"]
    assert second["duplicates"] == 5, second

