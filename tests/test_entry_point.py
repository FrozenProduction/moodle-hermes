"""The frozen entry point: no arguments opens the window, arguments are the CLI.

`MoodleHermes.exe` is windowed, so a wrong dispatch here is silent - no console, no traceback, just
nothing happening. These tests pin the dispatch and the crash log that makes such a failure readable.
"""
from __future__ import annotations

import importlib.util
import sys
from pathlib import Path

SCRIPT = Path(__file__).resolve().parent.parent / "scripts" / "entry_gui.py"


def load_entry():
    spec = importlib.util.spec_from_file_location("mh_entry_gui", SCRIPT)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_the_script_exists_where_the_spec_expects_it():
    """scripts/MoodleHermes.spec hardcodes this path; a rename would break the build, not a test."""
    assert SCRIPT.is_file()


def test_no_arguments_opens_the_window(monkeypatch):
    entry = load_entry()
    calls: list[str] = []

    import moodle_hermes.app.main as gui

    monkeypatch.setattr(gui, "main", lambda argv=None: calls.append("gui") or 0)

    assert entry.main([]) == 0
    assert calls == ["gui"]


def test_arguments_go_to_the_cli(monkeypatch):
    entry = load_entry()
    seen: list[list[str]] = []

    import moodle_hermes.__main__ as cli

    monkeypatch.setattr(cli, "main", lambda argv=None: seen.append(list(argv)) or 7)

    assert entry.main(["selftest"]) == 7
    assert seen == [["selftest"]]


def test_a_systemexit_from_argparse_is_not_a_crash(monkeypatch):
    """`--help` raises SystemExit(0); it must not be reported as a fatal crash."""
    entry = load_entry()

    import moodle_hermes.__main__ as cli

    def bail(argv=None):
        raise SystemExit(0)

    monkeypatch.setattr(cli, "main", bail)
    assert entry.main(["--help"]) == 0


def test_a_crash_is_written_to_the_fatal_log(monkeypatch, tmp_path):
    """No console exists in the shipped app: the report must land in a file."""
    entry = load_entry()
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path))

    import moodle_hermes.__main__ as cli

    def boom(argv=None):
        raise RuntimeError("selector drifted")

    monkeypatch.setattr(cli, "main", boom)

    assert entry.main(["sync"]) == 1
    log = tmp_path / "MoodleHermes" / "logs" / "fatal.log"
    assert log.is_file()
    text = log.read_text(encoding="utf-8")
    assert "selector drifted" in text
    assert "Traceback" in text


def test_a_failing_log_never_masks_the_original_error(monkeypatch, tmp_path):
    """If the log cannot be written, the process still exits non-zero instead of raising."""
    entry = load_entry()
    # A path that cannot be a directory: an existing file where the log dir should go.
    blocker = tmp_path / "blocked"
    blocker.write_text("not a directory", encoding="utf-8")
    monkeypatch.setenv("LOCALAPPDATA", str(blocker))

    import moodle_hermes.app.main as gui

    def boom(argv=None):
        raise RuntimeError("x")

    monkeypatch.setattr(gui, "main", boom)

    assert entry.main([]) == 1
    assert entry.write_fatal("x") is None

