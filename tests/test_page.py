"""Reading a page: sections, module links, text, and links in a section summary.

No sync and no downloads - one page load per fake page, so it ends in seconds. The full flow
(staging, dedupe, revisions) lives in test_sync.py.

Converted from moodle-tests/test_page.py. Two changes of substance, both required by the refactor:
EXTERNAL_LINKS_JS now takes the configured hosts as an argument, and the "our own host" fixtures use
the configured base_url instead of a literal university domain.
"""
from __future__ import annotations

import http.server
import threading
from urllib.parse import urlsplit

import pytest

from conftest import chromium_launchopts

from moodle_hermes.engine import pull

pytestmark = pytest.mark.browser

COURSE = """<html><body><div id="page-content">
<div id="page-header"><h1 class="page-header-headings">Integracao de Sistemas de Informacao</h1>
<div class="course-summary">A PRESENTE INFORMACAO NAO DISPENSA NEM SUBSTITUI A LEITURA DO
REGULAMENTO. O aluno deve entregar a proposta conforme o Anexo II.</div></div>
<div class="courseindex-drawer">Section outline Collapse Collapse all</div>
<div id="region-main">
<ul class="topics">
 <li class="section main" id="section-1"><h3 class="sectionname">material de apoio</h3>
   <div class="summary">
     <p>ETL - Material de Apoio. Algum material de apoio acerca de ETL (Kettle, Knime, MSSIS)</p>
     <p>ETL Books <a href="https://drive.example.org/drive/folders/BOOKS">pasta</a>
        (password: FakeFold3r-2026)</p>
     <p>ETL Videos <a href="https://drive.example.org/drive/folders/VIDEOS">videos</a></p>
   </div>
   <ul>
     <li class="activity"><a href="/mod/resource/view.php?id=11">ETL - 01 - Introducao</a></li>
     <li class="activity"><a href="/mod/folder/view.php?id=12">Material</a></li>
     <li class="activity"><a href="/mod/url/view.php?id=13">ETL kettle</a></li>
   </ul></li>
 <li class="section main" id="section-2"><h3 class="sectionname">Trabalho Pratico I</h3>
   <ul>
     <li class="activity"><a href="/mod/assign/view.php?id=14">entrega</a></li>
     <li class="activity"><a href="/mod/quiz/view.php?id=15">Quiz 01</a></li>
   </ul></li>
</ul></div></div></body></html>"""

PAGE = """<html><head><title>ETL kettle</title></head><body><div id="region-main">
<h1 class="page-header-headings">ETL kettle</h1>
<p>Documentacao e instrucoes de instalacao do Pentaho Data Integration.</p>
<a href="https://vendor.example.org/wp-content/uploads/2024/04/three-steps.pdf">Guia</a>
__OWN_HOST_LINK__
<a href="/pluginfile.php/9/user/icon/icone/f1">avatar</a>
<img src="/pluginfile.php/10/mod_page/content/0/diagrama.png">
</div></body></html>"""


class Handler(http.server.BaseHTTPRequestHandler):
    def do_GET(self):
        path = self.path.split("?")[0]
        own = urlsplit(pull.MOODLE).hostname or "localhost"
        page_html = PAGE.replace("__OWN_HOST_LINK__", f"https://{own}/2627/mod/url/view.php?id=13")
        body = (COURSE if "course/view.php" in path else page_html).encode()
        self.send_response(200)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *a):
        pass


@pytest.fixture(scope="module")
def srv():
    with http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler) as server:
        port = server.server_address[1]
        threading.Thread(target=server.serve_forever, daemon=True).start()
        yield f"http://127.0.0.1:{port}"
        server.shutdown()


@pytest.fixture(scope="module")
def page(srv):
    from playwright.sync_api import sync_playwright

    with sync_playwright() as p:
        browser = p.chromium.launch(**chromium_launchopts())
        pg = browser.new_page()
        yield pg
        try:
            browser.close()
        except Exception:
            pass


def test_sections_are_read_without_the_drawer(module_cfg, page, srv):
    page.goto(f"{srv}/course/view.php?id=1", wait_until="domcontentloaded")

    secs = pull.course_sections(page)

    assert [s for s, _ in secs] == ["material de apoio", "Trabalho Pratico I"], secs
    assert sum(len(m) for _, m in secs) == 5, secs


def test_section_summary_links_are_collected(module_cfg, page, srv):
    page.goto(f"{srv}/course/view.php?id=1", wait_until="domcontentloaded")

    links = pull.section_external_links(page)
    urls = [u for _, u, _ in links]

    assert "https://drive.example.org/drive/folders/BOOKS" in urls, urls
    assert "https://drive.example.org/drive/folders/VIDEOS" in urls, urls
    assert all(u.startswith("https://drive.example.org") for u in urls), urls
    assert links[0][0] == "material de apoio", links[0]


def test_course_text_keeps_the_page_above_region_main(module_cfg, page, srv):
    page.goto(f"{srv}/course/view.php?id=1", wait_until="domcontentloaded")

    text = pull.course_text(page)

    assert "FakeFold3r-2026" in text, text[:200]          # a password in a section summary
    # the summary lives ABOVE #region-main on a course page; reading only #region-main dropped
    # the Estágio regulations and kept the drawer chrome instead
    assert "NAO DISPENSA NEM SUBSTITUI" in text, text[:300]
    assert "Anexo II" in text, text[:300]
    assert "Section outline" not in text, "the course-index drawer leaked into the course text"
    assert "Collapse all" not in text, text[:300]
    assert "ETL - 01 - Introducao" in text, text[:300]


def test_avatars_are_filtered_and_content_kept(module_cfg, page, srv):
    page.goto(f"{srv}/mod/url/view.php?id=13", wait_until="domcontentloaded")

    got = pull.harvest_file_urls(page)

    assert len(got) == 1 and "diagrama.png" in got[0], got


def test_external_links_exclude_our_own_hosts(module_cfg, page, srv):
    page.goto(f"{srv}/mod/url/view.php?id=13", wait_until="domcontentloaded")

    ext = page.evaluate(pull.EXTERNAL_LINKS_JS, [pull.OWN_HOSTS]) or []
    urls = [e["url"] for e in ext]

    assert any("vendor.example.org" in u for u in urls), urls
    own = urlsplit(pull.MOODLE).hostname
    assert own and not any(own in u for u in urls), urls


def test_activity_title_and_page_text(module_cfg, page, srv):
    page.goto(f"{srv}/mod/url/view.php?id=13", wait_until="domcontentloaded")

    title = (page.evaluate(pull.ACTIVITY_JS) or {}).get("title", "")
    assert title == "ETL kettle", title

    text = pull.page_text(page, 5000)
    assert "instrucoes de instalacao" in text, text[:200]


# A course card exactly as Moodle Boost renders it: the accessibility label lives INSIDE the link,
# so `innerText` starts with "Course name" and the UC's real title is on the second line. The real
# dashboard produced a course called "Course name" on the first smoke test (28/11/2026).
BOOST_CARDS = """<html><body>
<div data-region="courses-view" data-totalcoursecount="3">
<div data-region="course-view-content">
 <div class="card coursebox">
  <a href="/course/view.php?id=21" class="aalink coursename">
    <span class="sr-only">Course name</span>
    ALG - Algorithms 26-27
  </a>
 </div>
 <div class="card coursebox">
  <a href="/course/view.php?id=22" class="aalink"><img src="i.png" alt=""></a>
  <h3 class="coursename">
    <span class="accesshide">Nome da disciplina</span>
    <a href="/course/view.php?id=22">NET - Computer Networks</a>
  </h3>
 </div>
 <div class="card coursebox">
  <a href="/course/view.php?id=23" class="aalink">
    <span class="sr-only">Course name</span>
  </a>
 </div>
</div></div></body></html>"""


def test_the_sr_only_course_name_label_is_never_a_course(module_cfg, page, srv):
    """Boost's `.sr-only` label must not become a UC titled "Course name".

    The label is inside the anchor on purpose: this is the markup the real dashboard served, and
    reading `innerText` straight turned it into a bogus course in moodle-courses.json.
    """
    page.set_content(BOOST_CARDS)

    links = pull.course_links(page)
    names = {link["url"].rsplit("=", 1)[-1]: link["name"] for link in links}

    assert names["21"] == "ALG - Algorithms 26-27", names
    assert names["22"] == "NET - Computer Networks", names
    # the third has nothing BUT the label: it must degrade to course-<id>, never to "Course name"
    assert names["23"] == "course-23", names
    assert not any("course name" in n.lower() for n in names.values()), names
    assert not any("nome da disciplina" in n.lower() for n in names.values()), names
