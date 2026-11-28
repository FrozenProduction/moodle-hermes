"""The browser profile lives in the app's own directory, never inside a uni/ tree.

The bug: `pull.configure()` fell back to `uni_root/.moodle-profile` when no profile was passed, so
any caller that forgot the argument recreated v1's in-tree profile — inside the folder the user
syncs, and inside the folder the app promises never to touch (§3D, §5).

These tests do not check one default against one constant: they check the property that matters,
"the profile is not inside the root", for the real case and for a root the user could pick.
"""
from __future__ import annotations

from pathlib import Path

import pytest

from moodle_hermes import config as cfg_mod
from moodle_hermes.engine import pull
from moodle_hermes.paths import app_dirs


@pytest.fixture(autouse=True)
def _restore(tmp_path: Path):
    """configure() writes module globals, so leave the engine as this test found it."""
    yield
    pull.configure(cfg=cfg_mod.defaults(), uni_root=tmp_path / "restore",
                   profile=tmp_path / "restore-profile")


def test_default_profile_is_the_app_directory(uni: Path, cfg: dict):
    pull.configure(cfg=cfg, uni_root=uni)

    assert pull.PROFILE == app_dirs().profile, f"expected the app dir, got {pull.PROFILE}"
    assert "MoodleHermes" in str(pull.PROFILE), pull.PROFILE


def test_default_profile_is_never_inside_the_uni_root(uni: Path, cfg: dict):
    pull.configure(cfg=cfg, uni_root=uni)

    assert not pull.PROFILE.is_relative_to(uni.resolve()), \
        f"the profile landed inside uni/: {pull.PROFILE}"
    assert pull.PROFILE != uni / ".moodle-profile", "v1's in-tree profile is back"


def test_the_old_location_is_never_used_even_for_an_odd_root(tmp_path: Path, cfg: dict):
    """A root called `uni` nested two levels down is exactly v1's shape."""
    root = tmp_path / "checkout" / "uni"
    root.mkdir(parents=True)

    pull.configure(cfg=cfg, uni_root=root)

    assert not pull.PROFILE.is_relative_to(root.resolve()), pull.PROFILE
    assert not (root / ".moodle-profile").exists(), "configure() created a profile inside uni/"


def test_an_explicit_profile_still_wins(tmp_path: Path, uni: Path, cfg: dict):
    """The CLI passes the app dir explicitly; a caller that passes one keeps it, including a test."""
    explicit = tmp_path / "chosen-profile"

    info = pull.configure(cfg=cfg, uni_root=uni, profile=explicit)

    assert pull.PROFILE == explicit
    assert info["profiles"] == str(explicit)


def test_the_cli_and_the_app_agree_on_the_location(uni: Path, cfg: dict, monkeypatch):
    """Both entry points must land on the same directory, or a login in one is invisible in the other."""
    monkeypatch.setenv("MOODLE_UNI", str(uni))
    from moodle_hermes.__main__ import build_parser, _bind
    from moodle_hermes.paths import app_dirs as dirs

    args = build_parser().parse_args(["where"])
    _bind(cfg, args, dirs())

    assert pull.PROFILE == dirs().profile, pull.PROFILE
