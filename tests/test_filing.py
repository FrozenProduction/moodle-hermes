"""Filing rules that once cost real files (audit 09/11/2026).

  1. a UC with no folder under classes/ must WAIT in the inbox, never be dropped into
     _nao-guardar-<date>/ (the folder the tool tells him to delete);
  2. a second file with the same name must not overwrite the archived revision.

Converted from moodle-tests/test_file.py: the same two assertions, now on a fixture tree and with
the filer called in-process instead of through a subprocess.
"""
from __future__ import annotations

import datetime
import json
from pathlib import Path

from moodle_hermes.engine import filing


def test_unmapped_uc_waits_in_the_inbox(uni: Path, cfg: dict, capsys):
    filing.configure(cfg=cfg, uni_root=uni, today="2026-11-27")
    unmapped = uni / "_INBOX" / "_MOODLE" / "Decision Support (ABC (DEG))" / "01 Aula"
    unmapped.mkdir(parents=True)
    (unmapped / "SAD01 - Aula.pdf").write_bytes(b"new UC material")

    assert filing.main([]) == 0
    out = capsys.readouterr().out

    assert (unmapped / "SAD01 - Aula.pdf").exists(), "an unmapped UC's file was moved out of the inbox"
    assert not list(uni.glob("_INBOX/_nao-guardar-*")), "an unmapped UC was dropped into _nao-guardar"
    assert "fica na _INBOX" in out, out[-400:]


def test_second_archive_copy_becomes_dunder_two(uni: Path, cfg: dict):
    today = "2026-11-27"
    filing.configure(cfg=cfg, uni_root=uni, today=today)
    staging = uni / "_INBOX" / "_MOODLE"
    course = "UC (ABC (DEG))"
    filed = uni / "classes" / "UC" / "moodle"
    (filed / "_source" / "revisoes-x").mkdir(parents=True)

    (uni / ".hermes" / "moodle-sync.json").write_text(json.dumps({
        "courses": [{"name": course, "dest": f"_INBOX/_MOODLE/{course}", "folder": "UC"}]}),
        encoding="utf-8")

    archive = filed / "_source" / f"revisoes-{today}"
    archive.mkdir(parents=True)
    (filed / "deck.pdf").write_bytes(b"OLD")
    (archive / "deck.pdf").write_bytes(b"FIRST ARCHIVED COPY")      # already archived today

    sec = staging / course / "01 Aula"
    sec.mkdir(parents=True)
    (sec / "deck.pdf").write_bytes(b"NEW")

    assert filing.main([]) == 0

    assert (filed / "deck.pdf").read_bytes() == b"NEW", "the revision was not filed"
    assert (archive / "deck.pdf").read_bytes() == b"FIRST ARCHIVED COPY", "the archive was overwritten"
    assert (archive / "deck__2.pdf").read_bytes() == b"OLD", "the old copy was not kept as __2"


def test_dry_run_moves_nothing(uni: Path, cfg: dict):
    """A dry run must not move a byte or create a folder.

    v1 wrote .hermes/moodle-file-last.json even on a dry run, and that is kept deliberately: it is
    the record of what the plan was, not a change to the tree.
    """
    filing.configure(cfg=cfg, uni_root=uni, today="2026-11-27", dry=True)
    staging = uni / "_INBOX" / "_MOODLE" / "UC (ABC (DEG))" / "01 Aula"
    staging.mkdir(parents=True)
    (staging / "deck.pdf").write_bytes(b"payload")
    dest = uni / "classes" / "UC" / "moodle"
    dest.mkdir(parents=True)

    assert filing.main([]) == 0

    assert (staging / "deck.pdf").exists(), "the dry run moved the file"
    assert not (dest / "deck.pdf").exists(), "the dry run filed the file"
    assert not list(uni.glob("_INBOX/_nao-guardar-*")), "the dry run created a drop folder"


def test_special_doc_rule_is_read_from_config(uni: Path, cfg: dict):
    """C1: SPECIAL_DOCS used to be a hardcoded dict in the filer. It is config now."""
    course = "Undergraduate Programme in Example Studies(ABC (DEG))"
    staging = uni / "_INBOX" / "_MOODLE" / course
    staging.mkdir(parents=True)
    (staging / "01-TEXTOS.md").write_text("regras do projeto", encoding="utf-8")

    cfg["filing"]["special_docs"] = [{
        "match": course, "from": "01-TEXTOS.md",
        "dest": "estagio/{today}-moodle-projeto-estagio.md"}]
    filing.configure(cfg=cfg, uni_root=uni, today="2026-11-27")
    assert filing.main([]) == 0

    target = uni / "estagio" / "2026-11-27-moodle-projeto-estagio.md"
    assert target.exists(), "the special-doc rule did not reach its destination"
    assert target.read_text(encoding="utf-8") == "regras do projeto"


def test_special_doc_dest_cannot_escape_the_root(uni: Path, cfg: dict, capsys):
    """A rule pointing outside uni/ is refused at configure time, not followed."""
    cfg["filing"]["special_docs"] = [{
        "match": "Anything", "from": "01-TEXTOS.md", "dest": "../../escaped.md"}]
    filing.configure(cfg=cfg, uni_root=uni, today="2026-11-27")
    out = capsys.readouterr().out

    assert "ignored filing rule" in out, out
    assert not (uni.parent / "escaped.md").exists()


def test_ignore_courses_and_dest_override_outside_classes(uni: Path, cfg: dict):
    ignored = uni / "_INBOX" / "_MOODLE" / "Etica Publica"
    ignored.mkdir(parents=True)
    (ignored / "doc.pdf").write_bytes(b"ignore-me")

    estagio = uni / "_INBOX" / "_MOODLE" / "Estágio (ESI (BCL))"
    estagio.mkdir(parents=True)
    (estagio / "00-LINKS.md").write_text("# Estágio\n\nUpdated 2026-12-06T12:00 - from u\n", encoding="utf-8")

    cfg["sync"]["ignore_courses"] = ["etica publica"]
    cfg["filing"]["dest_overrides"] = [{"match": "Estágio", "dest": "estagio/moodle"}]
    filing.configure(cfg=cfg, uni_root=uni, today="2026-12-06")
    assert filing.main([]) == 0

    assert (ignored / "doc.pdf").exists()
    assert (uni / "estagio" / "moodle" / "00-LINKS.md").exists()
