"""Path safety: names that come from Moodle, and paths that must stay inside a root.

§3E-3 of the brief, one test per clause: traversal, separators, control characters, Windows
reserved names, trailing dots and spaces, the 150-character stem rule, and the resolved-root check.
"""
from __future__ import annotations

from pathlib import Path

import pytest

from moodle_hermes.paths import (PathEscape, UniPaths, resolve_relative, safe_join,
                                 sanitize_folder, sanitize_name)


@pytest.mark.parametrize("hostile", [
    "../../etc/passwd",
    "..\\..\\windows\\system32\\config",
    "a/../../b.pdf",
    "/absolute/path.pdf",
    "C:\\Windows\\System32\\evil.dll",
])
def test_traversal_lands_inside_the_root(tmp_path: Path, hostile: str):
    got = safe_join(tmp_path, hostile)
    assert got == tmp_path.resolve() or got.is_relative_to(tmp_path.resolve()), got


def test_symlink_escape_is_refused(tmp_path: Path):
    root = tmp_path / "root"
    outside = tmp_path / "outside"
    root.mkdir()
    outside.mkdir()
    try:
        (root / "link").symlink_to(outside, target_is_directory=True)
    except (OSError, NotImplementedError):
        pytest.skip("OS does not allow unprivileged symlinks")

    with pytest.raises(PathEscape):
        safe_join(root, "link", "file.txt")


def test_reserved_windows_names_are_defused():
    for stem in ("CON", "PRN", "AUX", "NUL", "COM1", "LPT9"):
        got = sanitize_name(f"{stem}.pdf")
        assert got.startswith("_"), got
        assert got.lower() != f"{stem.lower()}.pdf"


def test_trailing_dots_and_spaces_are_stripped():
    assert sanitize_name("deck. . .pdf").strip().endswith("pdf")
    assert not sanitize_name("deck ").endswith(" ")
    assert not sanitize_name("deck.").endswith(".")


def test_separators_and_control_characters_become_spaces():
    assert "/" not in sanitize_name('a/b:c*?"<>|.pdf')
    assert "\x00" not in sanitize_name("a\x00b.pdf")
    assert "\n" not in sanitize_name("a\nb.pdf")


def test_stem_is_cut_at_150_and_extension_kept():
    """Q2 / §3E-3: v1's exact rule. stem <= 150, extension kept, total may exceed 150.

    This pins current behaviour on purpose: changing it would rename files already on disk and
    break md5 de-duplication and revision continuity.
    """
    name = sanitize_name("a" * 400 + ".pdf")
    stem, dot, ext = name.rpartition(".")
    assert len(stem) == 150, len(stem)
    assert dot == "." and ext == "pdf"

    long_ext = sanitize_name("deck." + "x" * 40)
    assert len(long_ext.rpartition(".")[2]) == 12, "the extension is cut at 12"


def test_empty_name_becomes_file():
    assert sanitize_name("") == "file"
    assert sanitize_name("...") == "file"


def test_accented_names_survive():
    assert sanitize_name("Introdução à Programação.pdf") == "Introdução à Programação.pdf"


def test_folder_name_cuts_on_a_word_boundary():
    got = sanitize_folder("Integration of Example Systems (ABC (DEG)) - 2026-2027", width=40)
    assert len(got) <= 40
    assert not got.endswith(" ")


def test_resolve_relative_honours_separators(tmp_path: Path):
    got = resolve_relative(tmp_path, "estagio/2026-11-27-projeto.md")
    assert got == tmp_path.resolve() / "estagio" / "2026-11-27-projeto.md"


@pytest.mark.parametrize("hostile", ["../escape.md", "a/../../escape.md", "/etc/passwd", "C:\\x.md", ""])
def test_resolve_relative_refuses_escapes(tmp_path: Path, hostile: str):
    with pytest.raises(PathEscape):
        resolve_relative(tmp_path, hostile)


def test_uni_paths_are_all_inside_the_root(tmp_path: Path):
    p = UniPaths(tmp_path)
    for value in (p.staging, p.inbox, p.classes, p.hermes, p.sync_json, p.cache_json,
                  p.courses_json, p.downloads, p.inspect_dir):
        assert value.is_relative_to(tmp_path), value


def test_relative_returns_a_manifest_path(tmp_path: Path):
    p = UniPaths(tmp_path)
    got = p.relative(tmp_path / "_INBOX" / "_MOODLE" / "IA" / "deck.pdf")
    assert got == "_INBOX/_MOODLE/IA/deck.pdf"
    assert "\\" not in got
