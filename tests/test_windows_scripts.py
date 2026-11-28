"""The Windows scripts are code: they are parse-checked, and their safety rules are asserted.

Linux cannot run `robocopy`, `WScript.Shell` or a real `.exe`, so the scripts are exercised on the
Windows host. What CAN be checked here is the part that fails silently and expensively: a syntax
error (the script dies after copying half the app), a destructive default (a bare Enter deleting the
user's config), and the wiring between the spec and the scripts.

When no PowerShell is installed these tests skip with an explicit reason. They never fail just
because the machine lacks pwsh - and they never pass by pretending they ran.
"""
from __future__ import annotations

import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
SCRIPTS = ROOT / "scripts"
PS1_FILES = sorted(SCRIPTS.glob("*.ps1"))


def find_pwsh() -> str | None:
    """pwsh if it is on PATH, or the unpacked copy this repo's own probes use."""
    found = shutil.which("pwsh") or shutil.which("powershell")
    if found:
        return found
    for candidate in (Path("/tmp/pwsh/pwsh"),):
        if candidate.is_file():
            return str(candidate)
    return None


PWSH = find_pwsh()

requires_pwsh = pytest.mark.skipif(
    PWSH is None,
    reason="neither pwsh nor powershell is installed, so the .ps1 files cannot be parsed here",
)


def run_ps(script: str, timeout: int = 90) -> subprocess.CompletedProcess:
    if sys.platform == "win32":
        env = os.environ.copy()
    else:
        env = {"DOTNET_SYSTEM_GLOBALIZATION_INVARIANT": "1", "PATH": "/usr/bin:/bin",
               "HOME": "/tmp"}
    return subprocess.run(
        [PWSH, "-NoProfile", "-NonInteractive", "-Command", script],
        capture_output=True, text=True, timeout=timeout, env=env,
    )


def test_all_the_scripts_the_brief_names_exist():
    """§3H names four scripts; a missing one is a broken install path, not a style nit."""
    assert (SCRIPTS / "build-windows.ps1").is_file()
    assert (SCRIPTS / "install.ps1").is_file()
    assert (SCRIPTS / "uninstall.ps1").is_file()
    assert (SCRIPTS / "MoodleHermes.spec").is_file()
    assert (SCRIPTS / "entry_gui.py").is_file()


@requires_pwsh
@pytest.mark.parametrize("path", PS1_FILES, ids=lambda p: p.name)
def test_every_script_parses(path: Path):
    """The PowerShell parser is the real gate: no execution, so it is safe to run anywhere."""
    script = (
        "$e=@(); $t=$null; $x=$null; "
        f"[System.Management.Automation.Language.Parser]::ParseFile('{path}',[ref]$t,[ref]$x)|Out-Null; "
        "foreach($m in $x){ $e += \"$($m.Extent.StartLineNumber): $($m.Message)\" }; "
        "if($e.Count){ $e -join \"`n\"; exit 1 } else { 'clean' }"
    )
    result = run_ps(script)
    assert result.returncode == 0, f"{path.name} does not parse:\n{result.stdout}{result.stderr}"
    assert "clean" in result.stdout


def test_the_destructive_prompts_default_to_no():
    """A bare Enter must never delete the config or the browser profile.

    This reads the scripts rather than running them, so it holds even where pwsh is absent: both
    prompts go through Ask-YesNo, and Ask-YesNo returns true only for an explicit yes.
    """
    uninstall = (SCRIPTS / "uninstall.ps1").read_text(encoding="utf-8")

    # Every prompt is phrased with a [y/N] default-No marker.
    assert re.search(r'"\[y/N\]"', uninstall) or "[y/N]" in uninstall
    # The matcher accepts yes-like answers only.
    assert re.search(r"-\s*match\s+'\^\(y\|yes\|s\|sim\)\$'", uninstall)
    # And an unavailable/unreadable host answers No, not Yes.
    assert "catch {\n        return $false" in uninstall or "return $false" in uninstall


def test_uninstall_removes_the_program_but_asks_about_the_two_data_dirs():
    """The program goes unconditionally; the user's config and session are each a question."""
    text = (SCRIPTS / "uninstall.ps1").read_text(encoding="utf-8")
    for name in ("ConfigDir", "DataDir", "Target", "StartLnk", "DeskLnk"):
        assert name in text, f"uninstall.ps1 no longer handles {name}"
    # -KeepData answers No to both without prompting.
    assert "[switch]$KeepData" in text
    assert "$KeepData" in text


def test_install_needs_no_elevation():
    """Any -Verb RunAs / admin check would mean the install cannot be per-user."""
    text = (SCRIPTS / "install.ps1").read_text(encoding="utf-8")
    assert "RunAs" not in text
    assert "Administrator" not in text
    # Everything it writes lives under the user's own profile.
    assert "$env:LOCALAPPDATA" in text
    assert "$env:APPDATA" in text


def test_install_and_uninstall_agree_on_every_path():
    """A path renamed in one script and not the other leaves an uninstallable app behind."""
    install = (SCRIPTS / "install.ps1").read_text(encoding="utf-8")
    uninstall = (SCRIPTS / "uninstall.ps1").read_text(encoding="utf-8")

    fragments = (
        "Programs\\MoodleHermes",                   # where the program is copied to
        "Microsoft\\Windows\\Start Menu\\Programs",  # the Start Menu folder
        "$AppName.lnk",                             # the shortcut name, from one variable
        "'Moodle Hermes'",                          # ...and that variable's value
        "'MoodleHermes'",                           # the config/data directory name
    )
    for fragment in fragments:
        assert fragment in install, f"install.ps1 lost {fragment!r}"
        assert fragment in uninstall, f"uninstall.ps1 lost {fragment!r}"

    # The two data directories are declared by both, from the same two env vars.
    for script, name in ((install, "install.ps1"), (uninstall, "uninstall.ps1")):
        assert re.search(r"^\$ConfigDir\s*=\s*Join-Path \$env:APPDATA\s+'MoodleHermes'", script,
                         re.MULTILINE), f"{name} does not declare the config directory"
        assert re.search(r"^\$DataDir\s*=\s*Join-Path \$env:LOCALAPPDATA\s+'MoodleHermes'", script,
                         re.MULTILINE), f"{name} does not declare the data directory"


def test_build_script_refuses_a_python_it_did_not_pin():
    """The build must use `py -3.12`, never whatever `python` happens to be."""
    text = (SCRIPTS / "build-windows.ps1").read_text(encoding="utf-8")
    assert "py -3.12" in text
    assert "winget install --id Python.Python.3.12" in text      # the exact hint
    # And it must never download a browser: only an invocation of the command counts, not the
    # sentence in the help block that says the command is deliberately absent.
    assert not re.search(r"^\s*&?\s*\S*python\.exe?\s+-m\s+playwright\s+install", text, re.MULTILINE)
    assert "playwright install chromium" not in text
    # It must run both gates the brief names before packaging.
    assert "moodle_hermes selftest" in text
    assert 'pytest -q tests -m' in text


def test_build_script_verifies_the_bundle_instead_of_trusting_flags():
    """The `datas` destination is a directory; getting it wrong yields index.html/index.html."""
    text = (SCRIPTS / "build-windows.ps1").read_text(encoding="utf-8")
    assert "moodle_hermes\\app\\ui" in text
    assert "-PathType Leaf" in text              # a directory at index.html must not pass
    assert "ms-playwright" in text               # and a bundled browser must fail the build
    assert "node.exe" in text


def test_the_spec_puts_the_ui_where_the_app_looks_for_it():
    """The spec's dest and app/main.py's UI_SUBDIR are one contract, checked from both sides."""
    import sys

    sys.path.insert(0, str(ROOT / "src"))
    from moodle_hermes.app import main as app_main

    spec = (SCRIPTS / "MoodleHermes.spec").read_text(encoding="utf-8")
    assert "moodle_hermes/app/ui" in spec
    assert "/".join(app_main.UI_SUBDIR) == "moodle_hermes/app/ui"
    # And the spec must never collect a browser. Assert on the code, not the prose that explains
    # why it does not: a bare substring test would match that explanation.
    assert "chromium-" not in spec
    assert "PLAYWRIGHT_BROWSERS_PATH" not in spec
    assert not re.search(r"^\s*datas\s*\+=?\s*collect_data_files\(\s*['\"]playwright['\"]\s*\)", spec,
                         re.MULTILINE)


def test_the_spec_bundles_the_playwright_driver():
    spec = (SCRIPTS / "MoodleHermes.spec").read_text(encoding="utf-8")
    assert 'subdir="driver"' in spec
    # console=False is what makes it --windowed: no console window for a GUI app.
    assert "console=False" in spec
    assert "icon=" in spec and "icon.ico" in spec


def test_inspect_is_reachable_from_the_cli():
    """v1's moodle-inspect.bat has one job: dump the served markup so a selector can be fixed from
    evidence. v2 kept `pull.cmd_inspect()` but never put it in the CLI's choices, which made it dead
    code and left that v1 workflow with no replacement at all."""
    from moodle_hermes.__main__ import build_parser

    parser = build_parser()
    command = next(a for a in parser._actions if a.dest == "command")
    assert "inspect" in command.choices, "the CLI cannot reach pull.cmd_inspect()"
