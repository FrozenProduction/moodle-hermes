"""Config: defaults, validation, atomic save, quarantine, root resolution.

Each test here corresponds to a promise in §3C of the brief.
"""
from __future__ import annotations

import json
from pathlib import Path

from moodle_hermes import config as cfg_mod


def test_defaults_round_trip_through_save_and_load(tmp_path: Path):
    path = tmp_path / "config.json"
    cfg = cfg_mod.defaults()

    cfg_mod.save(path, cfg)
    loaded, notice = cfg_mod.load(path)

    assert notice is None
    assert loaded["moodle"]["base_url"] == cfg_mod.DEFAULT["moodle"]["base_url"]
    assert loaded["sync"]["delay_s"] == 0.3
    assert loaded["browser"]["session_mode"] == "persistent"
    assert cfg_mod.DEFAULT["routing"] == {}, "no institution's course codes ship as a default"


def test_missing_file_is_defaults_and_no_notice(tmp_path: Path):
    loaded, notice = cfg_mod.load(tmp_path / "absent.json")
    assert notice is None
    assert loaded == cfg_mod.defaults()


def test_invalid_config_is_quarantined_not_fatal(tmp_path: Path):
    path = tmp_path / "config.json"
    path.write_text('{"schema_version": 1, "sync": {"delay_s": 99}}', encoding="utf-8")

    loaded, notice = cfg_mod.load(path)

    assert loaded == cfg_mod.defaults(), "a bad file must fall back to defaults"
    assert notice and "config.bad-" in notice
    quarantined = list(tmp_path.glob("config.bad-*.json"))
    assert len(quarantined) == 1
    assert not path.exists(), "the unusable file must be moved out of the way"


def test_broken_json_is_quarantined(tmp_path: Path):
    path = tmp_path / "config.json"
    path.write_text('{"schema_version": 1, "moodle": ', encoding="utf-8")

    loaded, notice = cfg_mod.load(path)

    assert loaded == cfg_mod.defaults()
    assert notice and "config.bad-" in notice


def test_unknown_keys_are_dropped_and_missing_ones_filled(tmp_path: Path):
    path = tmp_path / "config.json"
    path.write_text(json.dumps({
        "schema_version": 1,
        "evil": {"exec": "calc.exe"},
        "sync": {"delay_s": 1.5},
    }), encoding="utf-8")

    loaded, notice = cfg_mod.load(path)

    assert notice is None
    assert "evil" not in loaded, "an unknown key must not survive validation"
    assert loaded["sync"]["delay_s"] == 1.5
    assert loaded["sync"]["auto_file"] is False          # filled from the defaults
    assert loaded["browser"]["preferred"] == "auto"


def test_relative_uni_root_is_rejected(tmp_path: Path):
    path = tmp_path / "config.json"
    path.write_text(json.dumps({
        "schema_version": 1,
        "profiles": [{"name": "x", "uni_root": "uni", "default": True}],
    }), encoding="utf-8")

    _loaded, notice = cfg_mod.load(path)
    assert notice and "absolute" in notice


def test_two_default_profiles_are_rejected(tmp_path: Path):
    path = tmp_path / "config.json"
    path.write_text(json.dumps({
        "schema_version": 1,
        "profiles": [
            {"name": "a", "uni_root": str(tmp_path / "a"), "default": True},
            {"name": "b", "uni_root": str(tmp_path / "b"), "default": True},
        ],
    }), encoding="utf-8")

    _loaded, notice = cfg_mod.load(path)
    assert notice and "only one profile" in notice


def test_save_is_atomic_and_leaves_no_temp_file(tmp_path: Path):
    path = tmp_path / "nested" / "config.json"
    cfg_mod.save(path, cfg_mod.defaults())

    assert path.exists()
    assert not list(path.parent.glob("*.tmp")), "the temp file must be gone after os.replace"
    assert json.loads(path.read_text(encoding="utf-8"))["schema_version"] == 1


def test_save_refuses_an_invalid_config(tmp_path: Path):
    cfg = cfg_mod.defaults()
    cfg["sync"]["delay_s"] = 42
    try:
        cfg_mod.save(tmp_path / "config.json", cfg)
        raise AssertionError("save accepted an invalid config")
    except cfg_mod.ConfigError:
        pass
    assert not (tmp_path / "config.json").exists()


def test_root_resolution_order(tmp_path: Path, monkeypatch):
    cfg = cfg_mod.defaults()
    cfg["profiles"] = [{"name": "p", "uni_root": str(tmp_path / "from-profile"), "default": True}]

    root, why = cfg_mod.resolve_uni_root(cfg, str(tmp_path / "from-flag"))
    assert root == tmp_path / "from-flag" and why == "--uni-dir"

    monkeypatch.setenv("MOODLE_UNI", str(tmp_path / "from-env"))
    root, why = cfg_mod.resolve_uni_root(cfg, None)
    assert root == tmp_path / "from-env" and why == "MOODLE_UNI"

    monkeypatch.delenv("MOODLE_UNI")
    root, why = cfg_mod.resolve_uni_root(cfg, None)
    assert root == tmp_path / "from-profile" and "p" in why

    root, why = cfg_mod.resolve_uni_root(cfg_mod.defaults(), None)
    assert root is None and why == "", "no configured root is a question for the user"


def test_config_never_holds_a_secret():
    """The schema has no field a credential could hide in."""
    text = json.dumps(cfg_mod.DEFAULT).lower()
    for word in ("password", "passwd", "secret", "token", "cookie", "sesskey", "credential"):
        assert word not in text, f"a config field mentions {word}"


def test_filing_rules_are_part_of_the_schema_and_start_empty():
    """The rules are configurable, and the shipped defaults carry nobody's institution.

    A public default holding one student's degree, project folders and UC codes would leak their
    course list to every user; an empty list is the honest starting point.
    """
    cfg = cfg_mod.defaults()
    for key in ("special_docs", "dest_overrides"):
        assert key in cfg["filing"] and cfg["filing"][key] == [], key
    for key in ("skip_url_patterns", "extra_md5_roots", "ignore_courses"):
        assert key in cfg["sync"] and cfg["sync"][key] == [], key


def test_a_filing_rule_still_validates_when_one_is_configured():
    """Empty defaults must not mean the schema stopped checking the shape."""
    cfg = cfg_mod.defaults()
    cfg["filing"]["special_docs"] = [{"match": "X", "from": "01-TEXTOS.md", "dest": "docs/{today}.md"}]
    cfg["sync"]["extra_md5_roots"] = ["docs"]
    assert cfg_mod._check(cfg) == []


def test_skip_own_submissions_validates_bool():
    cfg = cfg_mod.defaults()
    assert cfg["sync"]["skip_own_submissions"] is False
    cfg["sync"]["skip_own_submissions"] = "yes"
    assert any("skip_own_submissions" in e for e in cfg_mod._check(cfg))
