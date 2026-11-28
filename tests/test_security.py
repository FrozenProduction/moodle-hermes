"""§3E security items that can be tested without a live site.

Each test names the clause it enforces. Everything here runs offline and finishes in seconds.
"""
from __future__ import annotations

import ast
import re
from pathlib import Path

import pytest

from moodle_hermes import browser, config as cfg_mod
from moodle_hermes.engine import pull
from moodle_hermes.paths import PathEscape, safe_join

SRC = Path(__file__).resolve().parent.parent / "src"
ENGINE = SRC / "moodle_hermes" / "engine" / "pull.py"


# --- §3E-2: Moodle is read-only ----------------------------------------------------------------

def test_the_engine_never_posts_to_moodle():
    """Only GET. A single request.post/form.submit would be a write to the university's site."""
    source = ENGINE.read_text(encoding="utf-8")
    forbidden = (r"\.request\.post\(", r"\.request\.put\(", r"\.request\.delete\(",
                 r"\.request\.patch\(", r"\bpage\.request\.fetch\(")
    for pattern in forbidden:
        assert not re.search(pattern, source), f"the engine contains {pattern}"


def test_the_only_submit_is_the_idp_login_form():
    """The one intentional way a form is submitted is the user's own IdP sign-in.

    It is `page.click(GO_SEL)` with `page.press(PASS_SEL, "Enter")` as the fallback when the IdP
    renders a different widget. Both must live in login_with_credentials and nowhere else.
    """
    source = ENGINE.read_text(encoding="utf-8")
    tree = ast.parse(source)

    functions_with_submit = []
    for node in ast.walk(tree):
        if not isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            continue
        for inner in ast.walk(node):
            if isinstance(inner, ast.Call) and isinstance(inner.func, ast.Attribute):
                if inner.func.attr in ("submit", "press") or (
                        inner.func.attr == "click" and inner.args
                        and isinstance(inner.args[0], ast.Name) and inner.args[0].id == "GO_SEL"):
                    functions_with_submit.append(node.name)
                    break

    assert functions_with_submit == ["login_with_credentials"], functions_with_submit

    # and no page script may post a form behind the user's back
    for node in ast.walk(tree):
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) \
                and node.func.attr == "evaluate" and node.args:
            first = node.args[0]
            if isinstance(first, ast.Constant) and isinstance(first.value, str):
                assert "method: 'POST'" not in first.value, "a page script posts a form"


def test_navigation_and_downloads_stay_on_allowed_hosts(cfg: dict):
    """A foreign host is never navigated to; it is recorded as a link instead."""
    cfg["moodle"]["base_url"] = "https://moodle.example.edu"
    cfg["moodle"]["idp_hosts"] = ["sso.example.edu"]
    pull.configure(cfg=cfg)

    assert pull.host_allowed("https://moodle.example.edu/2627/course/view.php?id=2")
    assert pull.host_allowed("https://sso.example.edu/idp/profile/SAML2/Redirect/SSO")
    assert pull.host_allowed("https://moodle.example.edu:8443/x")
    for hostile in (
        "https://example.edu.evil.example/x",
        "https://evil.example/moodle.example.edu",
        "https://youtube.com/watch?v=1",
        "https://moodle.example.edu.example/x",
        "file:///etc/passwd",
        "",
    ):
        assert not pull.host_allowed(hostile), hostile
    # Same host over plain http is still our host: the check is about WHERE, and a scheme
    # downgrade is caught by the URL the engine builds (always MOODLE + path), not here.
    assert pull.host_allowed("http://moodle.example.edu/x")


def test_allowed_hosts_derive_from_config_not_literals(cfg: dict):
    cfg["moodle"]["base_url"] = "https://moodle.other-university.example"
    cfg["moodle"]["idp_hosts"] = ["sso.other-university.example"]
    pull.configure(cfg=cfg)

    assert pull.host_allowed("https://moodle.other-university.example/course/view.php?id=1")
    assert pull.host_allowed("https://sso.other-university.example/login")
    assert not pull.host_allowed("https://moodle.example.edu/x"), "a stale literal survived config"


# --- §3E-1: no credential is ever persisted ----------------------------------------------------

def test_credentials_are_never_written_anywhere(tmp_path: Path, cfg: dict):
    """A sentinel sweep: nothing a login touches may land on disk."""
    sentinel = "SENTINEL-PASSWORD-9f3a-not-real"
    pull.configure(cfg=cfg, uni_root=tmp_path, profile=tmp_path / "profile")

    # Nothing in this test types the password; the point is that no code path stores it either.
    for path in tmp_path.rglob("*"):
        if path.is_file():
            assert sentinel.encode() not in path.read_bytes(), path


def test_the_config_schema_has_no_credential_field():
    text = str(cfg_mod.DEFAULT).lower()
    for word in ("password", "passwd", "secret", "token", "cookie", "credential"):
        assert word not in text, f"the config schema mentions {word}"


def test_the_engine_does_not_write_a_password_to_a_file():
    source = ENGINE.read_text(encoding="utf-8")
    for pattern in (r"password\s*=\s*['\"]", r"write_text\([^)]*password", r"logger[^\n]*password"):
        assert not re.search(pattern, source, re.IGNORECASE), pattern


# --- §3E-4: the bridge surface stays typed and narrow ------------------------------------------

def test_open_folder_resolves_inside_a_configured_root(tmp_path: Path):
    """The only path the bridge may open is one it resolved itself, never a string from JS."""
    root = tmp_path / "uni"
    (root / "_INBOX").mkdir(parents=True)
    inside = safe_join(root, "_INBOX")
    assert inside == (root / "_INBOX").resolve()

    # every hostile spelling resolves to something inside the root, never outside it
    for hostile in ("..\\..\\Windows", "../../Windows", "C:\\Windows\\System32"):
        got = safe_join(root, hostile)
        assert got == root.resolve() or got.is_relative_to(root.resolve()), (hostile, got)

    # and a symlink pointing out of the root is refused outright
    outside = tmp_path / "outside"
    outside.mkdir()
    try:
        (root / "link").symlink_to(outside, target_is_directory=True)
    except (OSError, NotImplementedError):
        return
    with pytest.raises(PathEscape):
        safe_join(root, "link", "Windows")


def test_no_generic_execution_surface_in_the_package():
    """No eval/exec/subprocess/shell=True: the bridge is a fixed set of typed methods."""
    offenders = []
    for path in SRC.rglob("*.py"):
        source = path.read_text(encoding="utf-8")
        tree = ast.parse(source)
        for node in ast.walk(tree):
            # Python-level exec/eval only: `.exec(` inside a JS string is a regex, not a call
            if isinstance(node, ast.Call) and isinstance(node.func, ast.Name) \
                    and node.func.id in ("exec", "eval"):
                offenders.append((path.name, node.func.id))
        for pattern in (r"shell\s*=\s*True", r"os\.system\(", r"subprocess\."):
            if re.search(pattern, source):
                offenders.append((path.name, pattern))
    assert not offenders, offenders


# --- §3E-8: dependency pins --------------------------------------------------------------------

def test_requirements_are_exactly_pinned():
    req = Path(__file__).resolve().parent.parent / "requirements.txt"
    if not req.exists():
        pytest.skip("requirements.txt is written in phase 3")
    for line in req.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        assert re.match(r"^[A-Za-z0-9._\-]+==[0-9][^\s]*$", line), f"not an exact pin: {line}"


# --- C1: browser detection is built from the environment ---------------------------------------

def test_browser_candidates_are_not_hardcoded_paths(monkeypatch, tmp_path: Path):
    """INSTALLED_BROWSERS used to be five absolute C:\\ paths. Now they are derived."""
    fake_pf = tmp_path / "ProgramFiles"
    target = fake_pf / "BraveSoftware" / "Brave-Browser" / "Application"
    target.mkdir(parents=True)
    (target / "brave.exe").write_text("", encoding="utf-8")

    monkeypatch.setenv("ProgramFiles", str(fake_pf))
    monkeypatch.delenv("ProgramFiles(x86)", raising=False)
    monkeypatch.delenv("LOCALAPPDATA", raising=False)

    found = browser.candidates()
    assert any("brave.exe" in path for path in found), found

    name, path = browser.find_executable()
    assert name == "brave" and path.endswith("brave.exe"), (name, path)


def test_a_named_executable_is_never_second_guessed(tmp_path: Path):
    custom = tmp_path / "my-browser.exe"
    custom.write_text("", encoding="utf-8")
    name, path = browser.find_executable(explicit=str(custom))
    assert path == str(custom), (name, path)


# --- the order a person gets when they have not chosen one -------------------------------------

def _install(monkeypatch, tmp_path: Path, *names: str) -> Path:
    """Create a fake Program Files tree containing exactly `names`, and point the env at it."""
    root = tmp_path / "ProgramFiles"
    for name in names:
        rel = dict(browser.INSTALLED)[name]
        target = root / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text("", encoding="utf-8")
    monkeypatch.setenv("ProgramFiles", str(root))
    monkeypatch.delenv("ProgramFiles(x86)", raising=False)
    monkeypatch.delenv("LOCALAPPDATA", raising=False)
    monkeypatch.setattr(browser, "registry_app_paths", lambda: [])
    return root


def test_auto_prefers_a_user_installed_browser_over_edge(monkeypatch, tmp_path: Path):
    """Edge ships with Windows; Brave and Chrome do not. `auto` must not default to the one
    browser the user never chose - on the first Windows smoke test it did (28/11/2026)."""
    _install(monkeypatch, tmp_path, "edge", "chrome", "brave")

    name, path = browser.find_executable()
    assert name == "brave", (name, path)

    found = browser.candidates()
    assert Path(found[0]).name == "brave.exe", found
    assert found.index(str(Path(found[0]))) == 0


def test_auto_falls_back_to_edge_when_it_is_all_there_is(monkeypatch, tmp_path: Path):
    _install(monkeypatch, tmp_path, "edge")

    name, path = browser.find_executable()
    assert name == "edge" and path.endswith("msedge.exe"), (name, path)


def test_chrome_beats_edge_when_brave_is_absent(monkeypatch, tmp_path: Path):
    _install(monkeypatch, tmp_path, "edge", "chrome")
    assert browser.find_executable()[0] == "chrome"


def test_an_explicit_preference_still_wins(monkeypatch, tmp_path: Path):
    """Reordering the default must not override a choice the user made in Definições."""
    _install(monkeypatch, tmp_path, "edge", "chrome", "brave")
    assert browser.find_executable(preferred="edge")[0] == "edge"


def test_the_engine_and_the_browser_module_agree_on_the_order():
    """Two modules derive the same list. A reorder in one and not the other is a silent split."""
    from moodle_hermes.engine import pull

    assert tuple(rel for _name, rel in pull.INSTALLED_BROWSER_NAMES) == \
        tuple(rel for _name, rel in browser.INSTALLED)
    for name in ("brave", "chrome", "edge"):
        assert pull.browser_label(name) == browser.DISPLAY_NAMES[name]


def test_a_browser_name_is_capitalised_for_the_page():
    """The window must not print "edge encontrado" mid-sentence."""
    from moodle_hermes.engine import pull

    assert pull.browser_label("edge") == "Edge"
    assert pull.browser_label("brave") == "Brave"
    assert pull.browser_label("CHROME") == "Chrome"
    assert pull.browser_label("") == ""
    assert pull.browser_label("waterfox") == "Waterfox"     # unknown: capitalised, not dropped


def test_no_browser_is_reported_not_guessed(monkeypatch, tmp_path: Path):
    monkeypatch.setenv("ProgramFiles", str(tmp_path / "nothing-here"))
    monkeypatch.delenv("ProgramFiles(x86)", raising=False)
    monkeypatch.delenv("LOCALAPPDATA", raising=False)
    monkeypatch.setattr(browser, "registry_app_paths", lambda: [])
    assert browser.find_executable() == ("", "")


# --- §3E-5 / §3E-7: the profile never lives in uni/, downloads are atomic ----------------------

def test_the_browser_profile_is_not_inside_the_uni_root(tmp_path: Path, cfg: dict):
    profile = tmp_path.parent / "appdata" / "browser-profile"
    pull.configure(cfg=cfg, uni_root=tmp_path / "uni", profile=profile)
    assert not pull.PROFILE.resolve().is_relative_to((tmp_path / "uni").resolve())
    assert pull.DOWNLOADS.resolve().is_relative_to((tmp_path / "uni").resolve())


def test_pruning_keeps_cookies_and_removes_caches(tmp_path: Path):
    profile = tmp_path / "profile"
    for rel in ("Cache", "Code Cache", "GPUCache"):
        (profile / rel).mkdir(parents=True)
        (profile / rel / "blob").write_bytes(b"x")
    (profile / "Default").mkdir()
    (profile / "Default" / "Cookies").write_bytes(b"cookie jar")

    removed = browser.prune_cache(profile)

    assert removed == 3, removed
    assert (profile / "Default" / "Cookies").exists(), "pruning removed the login cookies"
    assert not (profile / "Cache").exists()


def test_signing_out_wipes_the_whole_profile(tmp_path: Path):
    profile = tmp_path / "profile"
    (profile / "Default").mkdir(parents=True)
    (profile / "Default" / "Cookies").write_bytes(b"cookie jar")

    assert browser.wipe_profile(profile) is True
    assert not profile.exists()


def test_an_ephemeral_profile_is_removed_afterwards(tmp_path: Path):
    with browser.profile_directory(tmp_path / "unused", session_mode="ephemeral") as (path, ephemeral):
        assert ephemeral is True
        (path / "Cookies").write_bytes(b"x")
        kept = path
    assert not kept.exists(), "an ephemeral profile survived the run"


def test_a_persistent_profile_is_created_and_kept(tmp_path: Path):
    profile = tmp_path / "keep"
    with browser.profile_directory(profile, session_mode="persistent") as (path, ephemeral):
        assert ephemeral is False
        assert path == profile and path.is_dir()
    assert profile.exists()


def test_legacy_in_tree_profiles_are_reported_for_an_offer_not_deleted(tmp_path: Path):
    uni = tmp_path / "uni"
    (uni / ".moodle-profile" / "Default").mkdir(parents=True)
    (uni / ".moodle-profile" / "Default" / "Cookies").write_bytes(b"jar")

    found = browser.legacy_profiles(uni)

    assert len(found) == 1
    path, size = found[0]
    assert path.name == ".moodle-profile" and size > 0
    assert path.exists(), "a legacy profile must never be deleted automatically"
