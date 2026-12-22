"""Regression tests for v1.1.0 features: SemVer SSOT, updates check, WAF backoff, ephemeral
profiles, cache pruning, fast metadata dry-run, Moodle settings, and UI CSS specificity."""
from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace

import pytest

import moodle_hermes
from moodle_hermes import config as cfg_mod
from moodle_hermes import updates as updates_mod
from moodle_hermes.__main__ import build_parser
from moodle_hermes.app.api import Api
from moodle_hermes.engine import pull
from moodle_hermes.paths import AppDirs


def test_semver_single_source_of_truth():
    assert moodle_hermes.__version__ == "1.1.0"
    assert moodle_hermes.version_tuple("1.1.0") == (1, 1, 0, 0)
    assert moodle_hermes.version_tuple("2.3.4-rc.1+build") == (2, 3, 4, 0)


def test_cli_version_flag(capsys):
    parser = build_parser()
    with pytest.raises(SystemExit) as exc:
        parser.parse_args(["--version"])
    assert exc.value.code == 0
    out = capsys.readouterr().out
    assert moodle_hermes.__version__ in out


def test_bump_version_math():
    import importlib.util

    spec = importlib.util.spec_from_file_location(
        "bump_version",
        Path(__file__).resolve().parents[1] / "scripts" / "bump_version.py",
    )
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    assert mod.compute_next("1.1.0", "patch") == "1.1.1"
    assert mod.compute_next("1.1.0", "minor") == "1.2.0"
    assert mod.compute_next("1.1.0", "major") == "2.0.0"


def test_updates_semver_comparison_and_offline_opener():
    assert updates_mod.is_newer("1.2.0", "1.1.0") is True
    assert updates_mod.is_newer("v1.1.1", "1.1.0") is True
    assert updates_mod.is_newer("1.1.0", "1.1.0") is False
    assert updates_mod.is_newer("1.0.9", "1.1.0") is False

    fake_payload = json.dumps({
        "tag_name": "v1.2.0",
        "html_url": "https://github.com/FrozenProduction/moodle-hermes/releases/tag/v1.2.0",
        "published_at": "2026-12-25T10:00:00Z",
    }).encode("utf-8")
    res = updates_mod.check_latest_release(
        current="1.1.0",
        opener=lambda req, timeout: fake_payload,
    )
    assert res["ok"] is True
    assert res["update_available"] is True
    assert res["latest"] == "1.2.0"
    assert res["published_at"] == "2026-12-25"


def test_config_quarantine_reports_honestly_when_replace_fails(tmp_path: Path, monkeypatch):
    bad = tmp_path / "config.json"
    bad.write_text("{not-json", encoding="utf-8")

    def boom(_src, _dst):
        raise PermissionError("locked")

    monkeypatch.setattr(cfg_mod.os, "replace", boom)
    _cfg, notice = cfg_mod.load(bad)
    assert notice is not None
    assert "config.bad-" not in notice
    assert "Não foi possível movê-la" in notice


def test_parse_retry_after_bounds():
    assert pull._parse_retry_after("5") == 5.0
    assert pull._parse_retry_after("120") == 30.0
    assert pull._parse_retry_after("0") == 1.0
    assert pull._parse_retry_after("not-a-date") is None


def test_fast_dry_run_grab_uses_headers_without_browser_download(tmp_path: Path):
    cfg = cfg_mod.defaults()
    pull.configure(cfg=cfg, uni_root=tmp_path, profile=tmp_path / "prof")
    class_dir = tmp_path / "classes" / "ALG" / "moodle"
    class_dir.mkdir(parents=True)
    where = {"dest": tmp_path / "_INBOX" / "_MOODLE" / "ALG" / "01 Intro",
             "seen": {}, "class_dir": class_dir}

    class _NoDownloadPage:
        def expect_download(self, *a, **k):
            raise AssertionError("dry-run preview with 200 headers must not download file bytes")

    meta = {
        "status": 200,
        "ctype": "application/pdf",
        "cd": 'attachment; filename="Lecture01.pdf"',
        "len": "1048576",
        "lm": "Wed, 05 Nov 2026 10:00:00 GMT",
    }
    rec = pull.grab(
        _NoDownloadPage(),
        "https://moodle.example/pluginfile.php/1/mod_resource/content/0/Lecture01.pdf",
        where,
        dry=True,
        section="Intro",
        cache={},
        prefetched_meta=meta,
    )
    assert rec["action"] == "would-download"
    assert rec["name"] == "Lecture01.pdf"
    assert rec["bytes"] == 1048576


def test_ephemeral_and_persistent_close_context(tmp_path: Path, monkeypatch):
    ephemeral_dir = tmp_path / "eph-profile"
    ephemeral_dir.mkdir()
    (ephemeral_dir / "Cookies").write_text("x", encoding="utf-8")

    closed = []

    class FakeCtx:
        def close(self):
            closed.append(True)

    pull._ACTIVE_EPHEMERAL_PROFILE = ephemeral_dir
    pull.close_context(FakeCtx())
    assert closed == [True]
    assert not ephemeral_dir.exists()
    assert pull._ACTIVE_EPHEMERAL_PROFILE is None

    # Persistent mode prunes Chromium cache directories on close
    pers = tmp_path / "pers-profile"
    cache_dir = pers / "Cache"
    cache_dir.mkdir(parents=True)
    (cache_dir / "blob").write_bytes(b"123")
    pull.PROFILE = pers
    pull._ACTIVE_EPHEMERAL_PROFILE = None
    pull.close_context(FakeCtx())
    assert pers.exists()
    assert not cache_dir.exists()


def test_api_moodle_idp_hosts_and_file_now_and_check_updates(tmp_path: Path, monkeypatch):
    dirs = AppDirs(
        config=tmp_path / "cfg",
        data=tmp_path / "data",
        logs=tmp_path / "data" / "logs",
        profile=tmp_path / "data" / "browser-profile",
    )
    uni = tmp_path / "uni"
    (uni / "_INBOX" / "_MOODLE").mkdir(parents=True)
    (uni / "classes").mkdir(parents=True)
    (uni / ".hermes").mkdir(parents=True)
    cfg = cfg_mod.defaults()
    cfg["profiles"] = [{"name": "Default", "uni_root": str(uni), "default": True}]
    api = Api(dirs=dirs, cfg=cfg, uni_root=uni)

    saved = api.save_settings({
        "moodle": {
            "base_url": "https://elearning.uni.example/",
            "idp_hosts": ["https://idp.uni.example/sso", "login.uni.example"],
        }
    })
    assert saved["ok"] is True
    st = api.get_state()
    assert st["settings"]["moodle"]["base_url"] == "https://elearning.uni.example"
    assert st["settings"]["moodle"]["idp_hosts"] == ["idp.uni.example", "login.uni.example"]

    monkeypatch.setattr(
        updates_mod,
        "check_latest_release",
        lambda current: {
            "ok": True, "current": current, "latest": "1.1.0",
            "update_available": False, "url": "https://github.com/FrozenProduction/moodle-hermes/releases/latest",
            "published_at": "2026-12-22",
        },
    )
    upd = api.check_updates()
    assert upd["ok"] is True and upd["update_available"] is False

    filed = api.file_now()
    assert filed["ok"] is True


def test_kind_table_cell_specificity_beats_generic_td():
    css = (Path(__file__).resolve().parents[1] / "src" / "moodle_hermes" / "app" / "ui" / "app.css").read_text(encoding="utf-8")
    assert ".table td.kind--new" in css
    assert ".table td.kind--revised" in css
    assert ".table td.kind--skipped" in css
    assert ".table td.kind--blind" in css


def test_progress_marks_previous_zero_course_finished_and_logs_to_disk(tmp_path: Path):
    dirs = AppDirs(
        config=tmp_path / "cfg",
        data=tmp_path / "data",
        logs=tmp_path / "data" / "logs",
        profile=tmp_path / "data" / "browser-profile",
    )
    uni = tmp_path / "uni"
    (uni / "_INBOX" / "_MOODLE").mkdir(parents=True)
    (uni / "classes").mkdir(parents=True)
    (uni / ".hermes").mkdir(parents=True)
    cfg = cfg_mod.defaults()
    cfg["profiles"] = [{"name": "Default", "uni_root": str(uni), "default": True}]
    api = Api(dirs=dirs, cfg=cfg, uni_root=uni)

    api._on_progress("Intro", 0, 0)
    api._on_progress("Algorithms", 1, 5)
    polled = api.poll({"cursor": 0})
    by_course = {row["course"]: row for row in polled["progress"]}
    assert by_course["Intro"]["finished"] is True
    assert by_course["Algorithms"]["finished"] is False

    api._on_progress("Algorithms", 5, 5)
    polled2 = api.poll({"cursor": 0})
    by_course2 = {row["course"]: row for row in polled2["progress"]}
    assert by_course2["Algorithms"]["finished"] is True

    # Disk log receives redacted lines (never leaks session cookies or e-mails)
    api._append_log("sync ok MoodleSession=secret123 user@example.com")
    log_file = dirs.logs / "moodle-hermes.log"
    assert log_file.is_file()
    content = log_file.read_text(encoding="utf-8")
    assert "sync ok" in content
    assert "secret123" not in content
    assert "user@example.com" not in content


def test_batch_resolve_parses_html_wrapped_resources():
    assert "DOMParser" in pull.BATCH_RESOLVE_JS
    assert "ctype.includes('text/html')" in pull.BATCH_RESOLVE_JS


def test_brand_vector_svg_is_lightweight_true_vector():
    svg_path = Path(__file__).resolve().parents[1] / "assets" / "brand" / "logo.svg"
    assert svg_path.is_file()
    raw = svg_path.read_text(encoding="utf-8")
    assert raw.startswith("<svg ")
    assert "data:image/" not in raw
    assert len(raw.encode("utf-8")) < 8192


def test_dry_run_recovers_utf8_content_disposition_filename(tmp_path: Path):
    cfg = cfg_mod.defaults()
    pull.configure(cfg=cfg, uni_root=tmp_path, profile=tmp_path / "prof")
    where = {"dest": tmp_path / "_INBOX" / "_MOODLE" / "UC" / "01 Sec", "seen": {}, "class_dir": None}

    class _NoDl:
        def expect_download(self, *a, **k):
            raise AssertionError("must not download in dry-run")

    # Simulate fetch() decoding Moodle's raw UTF-8 Content-Disposition header as Latin-1
    latin1_mojibake = "Resultado Provisório.pdf".encode("utf-8").decode("latin-1")
    meta = {
        "status": 200,
        "ctype": "application/pdf",
        "cd": f'inline; filename="{latin1_mojibake}"',
        "len": "12345",
    }
    rec = pull.grab(
        _NoDl(),
        "https://moodle.example/pluginfile.php/1/mod_resource/content/0/file.pdf",
        where,
        dry=True,
        section="Sec",
        cache={},
        prefetched_meta=meta,
    )
    assert rec["action"] == "would-download"
    assert rec["name"] == "Resultado Provisório.pdf"


def test_filing_main_honors_dry_run_flag(tmp_path: Path):
    from moodle_hermes.engine import filing

    uni = tmp_path / "uni"
    staged = uni / "_INBOX" / "_MOODLE" / "Algoritmos" / "01 Intro"
    staged.mkdir(parents=True)
    src = staged / "slides.pdf"
    src.write_bytes(b"%PDF-1.4 demo")
    (uni / "classes" / "Algoritmos" / "moodle").mkdir(parents=True)

    cfg = cfg_mod.defaults()
    filing.configure(cfg=cfg, uni_root=uni, dry=False)
    rc = filing.main(["--dry-run"])
    assert rc == 0
    assert src.exists()
    assert not (uni / "classes" / "Algoritmos" / "moodle" / "slides.pdf").exists()


def test_preview_and_sync_distinguish_run_kind(tmp_path: Path):
    dirs = AppDirs(
        config=tmp_path / "cfg",
        data=tmp_path / "data",
        logs=tmp_path / "data" / "logs",
        profile=tmp_path / "data" / "browser-profile",
    )
    uni = tmp_path / "uni"
    (uni / "_INBOX" / "_MOODLE").mkdir(parents=True)
    (uni / "classes").mkdir(parents=True)
    (uni / ".hermes").mkdir(parents=True)
    cfg = cfg_mod.defaults()
    cfg["profiles"] = [{"name": "Default", "uni_root": str(uni), "default": True}]
    api = Api(dirs=dirs, cfg=cfg, uni_root=uni, runner=lambda **kw: 0)
    api._start_worker("preview", lambda: 0)
    api._thread.join(timeout=5)
    st = api.get_state()
    assert st["run"]["phase"] == "done"
    assert st["run"]["kind"] == "preview"
    assert st["last_run"]["kind"] == "preview"


def test_configure_binds_academic_year_from_config(tmp_path: Path):
    cfg = cfg_mod.defaults()
    cfg["year"] = "2728"
    pull.configure(cfg=cfg, uni_root=tmp_path, profile=tmp_path / "prof")
    assert pull.YEAR == "2728"

    cfg["year"] = "auto"
    pull.configure(cfg=cfg, uni_root=tmp_path, profile=tmp_path / "prof")
    assert pull.YEAR is None


def test_normalize_uni_root_snaps_inbox_subfolder_to_parent(tmp_path: Path):
    from moodle_hermes.paths import normalize_uni_root

    uni = tmp_path / "uni"
    (uni / "classes").mkdir(parents=True)
    inbox = uni / "_INBOX"
    staging = inbox / "_MOODLE"
    staging.mkdir(parents=True)

    root1, corr1 = normalize_uni_root(inbox)
    assert root1 == uni and corr1 is True

    root2, corr2 = normalize_uni_root(staging)
    assert root2 == uni and corr2 is True

    root3, corr3 = normalize_uni_root(uni)
    assert root3 == uni and corr3 is False

    # Unrelated _INBOX with no sibling classes/.hermes stays untouched
    lone = tmp_path / "other" / "_INBOX"
    lone.mkdir(parents=True)
    root4, corr4 = normalize_uni_root(lone)
    assert root4 == lone and corr4 is False


def test_find_base_supports_root_mounted_moodle_and_prefixed_year(monkeypatch, tmp_path: Path):
    cfg = cfg_mod.defaults()
    cfg["moodle"]["base_url"] = "https://moodle.uni.example"
    pull.configure(cfg=cfg, uni_root=tmp_path, profile=tmp_path / "prof")

    class FakeLoc:
        def all(self):
            return []

    class FakePage:
        def __init__(self):
            self.url = ""

        def locator(self, _sel):
            return FakeLoc()

    def fake_goto(page, url, **_kw):
        page.url = url
        if url.endswith("/2627/"):
            return SimpleNamespace(status=404)
        return SimpleNamespace(status=200)

    monkeypatch.setattr(pull, "goto", fake_goto)
    assert pull.find_base(FakePage(), year="2627") == "https://moodle.uni.example"

    # Base URL that already carries a 4-digit year segment is returned directly
    cfg["moodle"]["base_url"] = "https://elearning.uni.example/2728"
    pull.configure(cfg=cfg, uni_root=tmp_path, profile=tmp_path / "prof")
    assert pull.find_base(FakePage(), year=None) == "https://elearning.uni.example/2728"


def test_class_folder_auto_routes_renamed_future_courses_unambiguously(tmp_path: Path):
    uni = tmp_path / "uni"
    (uni / "classes" / "Inteligência Artificial").mkdir(parents=True)
    (uni / "classes" / "Projeto Aplicado").mkdir(parents=True)
    cfg = cfg_mod.defaults()
    pull.configure(cfg=cfg, uni_root=uni, profile=tmp_path / "prof")

    assert pull.class_folder("Inteligência Artificial (ESI (BCL))") == "Inteligência Artificial"
    assert pull.class_folder("2728 - Inteligência Artificial - TP (ESI)") == "Inteligência Artificial"
    assert pull.class_folder("Cadeira Totalmente Nova (ESI)") == ""


def test_dry_run_detects_already_saved_and_revised_files_in_subfolders(tmp_path: Path):
    uni = tmp_path / "uni"
    materia = uni / "classes" / "ISI" / "moodle" / "materia"
    materia.mkdir(parents=True)
    deck = materia / "Slides01.pdf"
    deck.write_bytes(b"0123456789")  # 10 bytes

    cfg = cfg_mod.defaults()
    pull.configure(cfg=cfg, uni_root=uni, profile=tmp_path / "prof")
    seen = pull.md5_index(uni / "classes" / "ISI")
    where = {
        "dest": uni / "_INBOX" / "_MOODLE" / "ISI" / "01 Intro",
        "seen": seen,
        "class_dir": uni / "classes" / "ISI" / "moodle",
    }

    class _NoDl:
        def expect_download(self, *a, **k):
            raise AssertionError("dry-run must not download")

    same_meta = {"status": 200, "ctype": "application/pdf", "cd": 'inline; filename="Slides01.pdf"', "len": "10"}
    rec_same = pull.grab(_NoDl(), "https://moodle.example/pluginfile.php/1/Slides01.pdf",
                         where, dry=True, section="Intro", cache={}, prefetched_meta=same_meta)
    assert rec_same["action"] == "already-saved"

    rev_meta = {"status": 200, "ctype": "application/pdf", "cd": 'inline; filename="Slides01.pdf"', "len": "99"}
    rec_rev = pull.grab(_NoDl(), "https://moodle.example/pluginfile.php/1/Slides01.pdf",
                        where, dry=True, section="Intro", cache={}, prefetched_meta=rev_meta)
    assert rec_rev["action"] == "revised"

