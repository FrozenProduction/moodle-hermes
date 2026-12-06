"""The two v1 fixes that were written but never took effect, pinned so they cannot regress.

`clean_url` (pull.py) and `archive_snapshot` (filing.py) both existed in v1 and both were live
no-ops: `moodle_pull.py` ran from a stale `__pycache__` that predated `clean_url`, and the filer
never called `archive_snapshot` at all. Every test below asserts the OUTCOME a user sees - a clean
href in `00-LINKS.md`, a dated copy on disk - not that a particular function was called.

Parity is asserted against the LIVE v1 source, read with `ast` and executed in isolation: the
brief says "port", so a rewrite that drifts from the code already running is a bug even when the
new answer looks nicer. The two quirks that parity test exposes are pinned separately, below.
"""
from __future__ import annotations

import ast
import json
import os
import re
from pathlib import Path

import pytest

from moodle_hermes import config as cfg_mod
from moodle_hermes.engine import filing, pull

# The v1 reference engine, for the parity tests. It is not part of this repo and never ships: point
# `MH_V1_PULL` at a copy if you want those tests to run, otherwise they skip (which is the default).
V1_PULL = Path(os.environ.get("MH_V1_PULL", "")).expanduser() if os.environ.get("MH_V1_PULL") else None

# A real merged href: two anchors joined when a teacher's tag was left unclosed (18/11/2026).
MERGED_DRIVE = (
    "https://docs.google.com/document/d/1A2b3C4d5E6f7G8h9I0jKlMnOpQrStUvWxYz01234/edit?usp=sharing"
    "COURSE42%20Complex%20Search%2C%20https%3A%2F%2Fdocs.google.com%2Fdocument%2Fd%2Fzzz%2Fedit"
)
MERGED_COLAB = (
    "https://colab.research.google.com/drive/1AbCdEfGhIjKlMnOpQrStUvWxYz0123456789"
    "%20SHEET7%2C%20https%3A%2F%2Fcolab.research.google.com%2Fdrive%2Fother"
)
MERGED_DRIVE_FILE = (
    "https://drive.google.com/file/d/1AbCdEfGhIjKlMnOpQrStUvWxYz0123456/view"
    "%2C%20https%3A%2F%2Fexample.test%2Fother"
)
PLAIN_URLS = (
    "https://moodle.example.edu/mod/resource/view.php?id=12345",
    "https://www.youtube.com/watch?v=dQw4w9WgXcQ&list=PL123",
    "https://docs.google.com/document/d/1A2b3C4d5E6f7G8h9I0jKlMnOpQrStUvWxYz01234/edit",
    "",
)

CORPUS = (MERGED_DRIVE, MERGED_COLAB, MERGED_DRIVE_FILE, *PLAIN_URLS,
          "https://moodle.example.edu/mod/url/view.php?id=9%2C%20https%3A%2F%2Fexample.test%2Fpage",
          "https://a.test/one https://b.test/two",
          "  https://a.test/x  ")


def _v1_clean_url():
    """v1's `clean_url`, cut out of the live file and executed alone. Skips if v1 is absent."""
    if V1_PULL is None or not V1_PULL.exists():
        pytest.skip(f"the v1 reference is not present: {V1_PULL}")
    tree = ast.parse(V1_PULL.read_text(encoding="utf-8", errors="replace"))
    found = [n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name == "clean_url"]
    if not found:
        pytest.skip("v1 has no clean_url (this is the bug the port fixes)")
    node = found[0]
    namespace: dict = {"re": re}
    module = ast.Module(body=[node], type_ignores=[])
    exec(compile(module, "<v1>", "exec"), namespace)
    return namespace["clean_url"]


class TestCleanUrl:
    def test_the_port_is_byte_identical_to_the_live_v1_function(self):
        v1 = _v1_clean_url()
        for url in CORPUS:
            assert pull.clean_url(url) == v1(url), f"drift from v1 on {url!r}"

    def test_merged_drive_href_keeps_only_the_document(self):
        assert pull.clean_url(MERGED_DRIVE) == (
            "https://docs.google.com/document/d/1A2b3C4d5E6f7G8h9I0jKlMnOpQrStUvWxYz01234")

    def test_drive_file_href_is_rebuilt_from_its_id(self):
        assert pull.clean_url(MERGED_DRIVE_FILE) == (
            "https://drive.google.com/file/d/1AbCdEfGhIjKlMnOpQrStUvWxYz0123456")

    def test_a_plain_url_is_untouched_byte_for_byte(self):
        for url in PLAIN_URLS:
            assert pull.clean_url(url) == url

    def test_a_url_with_a_literal_second_http_is_cut_at_it(self):
        assert pull.clean_url("https://a.test/one https://b.test/two") == "https://a.test/one"
        assert pull.clean_url("  https://a.test/x  ") == "https://a.test/x"

    def test_known_quirk_a_colab_merge_keeps_a_percent_encoded_tail(self):
        """v1 leaves `%20SHEET7` on a merged Colab href: `/drive/<id>` is not its `/d/<id>/` shape.

        Pinned rather than fixed. `clean_url` is a live v1 routine whose output already sits in
        every `00-LINKS.md` on disk; changing its result is a behaviour change, not a port, so it
        is reported to the user instead of made silently. Colab ignores a trailing fragment, so
        the link still opens.
        """
        assert pull.clean_url(MERGED_COLAB) == (
            "https://colab.research.google.com/drive/"
            "1AbCdEfGhIjKlMnOpQrStUvWxYz0123456789%20SHEET7")

    def test_known_quirk_a_query_value_containing_http_is_truncated(self):
        """v1 cuts at ANY second literal `http`, including inside a query value.

        Pinned for the same reason as the quirk above: it is the shipped behaviour. No URL in the
        current `00-LINKS.md` files looks like this, so it has never bitten; if one ever does, the
        fix belongs in one place with its own test, not here by accident.
        """
        assert pull.clean_url("https://example.test/a?b=http%3A%2F%2Fc") == \
            "https://example.test/a?b="

    def test_write_links_doc_writes_the_clean_href(self, tmp_path: Path):
        entry = {"name": "AAA - Alpha Analysis", "url": "https://moodle.example.edu/c/1",
                 "links": [{"section": "Aula 3", "module": "Complex Search",
                            "type": "url", "url": MERGED_DRIVE},
                           {"section": "Aula 4", "module": "SHEET7",
                            "type": "url", "url": "https://moodle.example.edu/mod/url/view.php?id=7"}]}
        out = pull.write_links_doc(entry, tmp_path / "staged", dry=False)
        assert out is not None
        text = out.read_text(encoding="utf-8")
        assert MERGED_DRIVE not in text, "the merged href was written to 00-LINKS.md"
        assert "COURSE42%20Complex" not in text
        assert ("https://docs.google.com/document/d/"
                "1A2b3C4d5E6f7G8h9I0jKlMnOpQrStUvWxYz01234") in text
        assert "https://moodle.example.edu/mod/url/view.php?id=7" in text

    def test_write_links_doc_still_returns_none_on_a_dry_run(self, tmp_path: Path):
        entry = {"name": "IA", "url": "u", "links": [{"url": MERGED_DRIVE, "type": "url"}]}
        assert pull.write_links_doc(entry, tmp_path / "staged", dry=True) is None
        assert not (tmp_path / "staged").exists()


class TestArchiveSnapshot:
    def _filed_course(self, uni: Path) -> Path:
        """A course folder with an old 01-TEXTOS.md already in _source/."""
        dest = uni / "classes" / "UC" / "moodle"
        (dest / "_source").mkdir(parents=True)
        (dest / "_source" / "00-TEXTOS.md").write_text(
            "# Texto extraído 2026-11-10\n\no que o professor tinha posto antes\n", encoding="utf-8")
        manifest = {"courses": [{"name": "UC", "dest": "_INBOX/_MOODLE/UC (ABC (DEG))",
                                 "folder": "UC"}]}
        (uni / ".hermes" / "moodle-sync.json").write_text(json.dumps(manifest), encoding="utf-8")
        return dest

    def test_a_new_dump_archives_the_one_it_replaces(self, uni: Path, cfg: dict):
        dest = self._filed_course(uni)
        staged = uni / "_INBOX" / "_MOODLE" / "UC (ABC (DEG))"
        staged.mkdir(parents=True)
        (staged / "01-TEXTOS.md").write_text(
            "# Texto extraído 2026-11-24\n\no que o professor tem agora\n", encoding="utf-8")
        filing.configure(cfg=cfg, uni_root=uni, today="2026-11-27")

        assert filing.main([]) == 0

        snapshots = sorted((dest / "_source" / "snapshots").iterdir())
        assert len(snapshots) == 1, f"expected one snapshot, got {snapshots}"
        # Dated from the file's own "Texto extraído" line, not from mtime or today.
        assert snapshots[0].name == "2026-11-10-00-TEXTOS.md"
        assert "tinha posto antes" in snapshots[0].read_text(encoding="utf-8")
        assert "tem agora" in (dest / "_source" / "00-TEXTOS.md").read_text(encoding="utf-8")

    def test_an_identical_dump_is_not_archived(self, uni: Path, cfg: dict):
        dest = self._filed_course(uni)
        staged = uni / "_INBOX" / "_MOODLE" / "UC (ABC (DEG))"
        staged.mkdir(parents=True)
        same = (dest / "_source" / "00-TEXTOS.md").read_text(encoding="utf-8")
        (staged / "01-TEXTOS.md").write_text(same, encoding="utf-8")
        filing.configure(cfg=cfg, uni_root=uni, today="2026-11-27")

        assert filing.main([]) == 0
        assert not (dest / "_source" / "snapshots").exists(), \
            "an unchanged dump produced a snapshot, so every sync would grow the tree by a copy"

    def test_a_dry_run_archives_nothing(self, uni: Path, cfg: dict):
        dest = self._filed_course(uni)
        staged = uni / "_INBOX" / "_MOODLE" / "UC (ABC (DEG))"
        staged.mkdir(parents=True)
        (staged / "01-TEXTOS.md").write_text("# Texto extraído 2026-11-24\nnew\n", encoding="utf-8")
        filing.configure(cfg=cfg, uni_root=uni, dry=True, today="2026-11-27")

        assert filing.main([]) == 0
        assert not (dest / "_source" / "snapshots").exists(), "a dry run created a folder"
        assert "tinha posto antes" in (dest / "_source" / "00-TEXTOS.md").read_text(encoding="utf-8")

    def test_two_dumps_on_the_same_day_never_overwrite_each_other(self, uni: Path, cfg: dict):
        dest = self._filed_course(uni)
        snapshots = dest / "_source" / "snapshots"
        snapshots.mkdir()
        (snapshots / "2026-11-10-00-TEXTOS.md").write_text("first", encoding="utf-8")
        staged = uni / "_INBOX" / "_MOODLE" / "UC (ABC (DEG))"
        staged.mkdir(parents=True)
        (staged / "01-TEXTOS.md").write_text("# Texto extraído 2026-11-24\nnew\n", encoding="utf-8")
        filing.configure(cfg=cfg, uni_root=uni, today="2026-11-27")

        assert filing.main([]) == 0
        names = sorted(p.name for p in snapshots.iterdir())
        assert names == ["2026-11-10-00-TEXTOS.md", "2026-11-10-00-TEXTOS__2.md"], names
        assert (snapshots / "2026-11-10-00-TEXTOS.md").read_text(encoding="utf-8") == "first"

    def test_the_snapshot_date_falls_back_to_today_when_the_dump_has_no_date(
            self, uni: Path, cfg: dict):
        dest = self._filed_course(uni)
        (dest / "_source" / "00-TEXTOS.md").write_text("no date in here", encoding="utf-8")
        staged = uni / "_INBOX" / "_MOODLE" / "UC (ABC (DEG))"
        staged.mkdir(parents=True)
        (staged / "01-TEXTOS.md").write_text("# Texto extraído 2026-11-24\nnew\n", encoding="utf-8")
        filing.configure(cfg=cfg, uni_root=uni, today="2026-11-27")

        assert filing.main([]) == 0
        assert (dest / "_source" / "snapshots" / "2026-11-27-00-TEXTOS.md").exists()

    def test_links_md_is_archived_too(self, uni: Path, cfg: dict):
        # The two dumps must differ in CONTENT, not only in their "Updated" header: an index whose
        # only change is the extraction timestamp is deliberately not archived (`_index_content_digest`
        # strips that line), so a header-only difference would pin the opposite behaviour.
        dest = self._filed_course(uni)
        (dest / "00-LINKS.md").write_text(
            "# UC\n\nUpdated 2026-11-10T09:00 - from u\n\n| Aula | Link |\n|---|---|\n| T1 | old |\n",
            encoding="utf-8")
        staged = uni / "_INBOX" / "_MOODLE" / "UC (ABC (DEG))"
        staged.mkdir(parents=True)
        (staged / "00-LINKS.md").write_text(
            "# UC\n\nUpdated 2026-11-24T09:00 - from u\n\n| Aula | Link |\n|---|---|\n| T2 | new |\n",
            encoding="utf-8")
        filing.configure(cfg=cfg, uni_root=uni, today="2026-11-27")

        assert filing.main([]) == 0
        assert (dest / "snapshots" / "2026-11-10-00-LINKS.md").exists()
        assert "2026-11-24" in (dest / "00-LINKS.md").read_text(encoding="utf-8")
