"""The frozen entry point: one executable that opens the window, and still answers the CLI.

WHY THIS FILE EXISTS
    PyInstaller needs a script, not `-m moodle_hermes`, so the bundle gets a real entry point. Keeping
    the dispatch here (instead of duplicating argparse) means `MoodleHermes.exe` and
    `python -m moodle_hermes` cannot drift apart - the frozen exe calls the same `main()`.

WHY THE CRASH LOG
    `--windowed` means no console: an exception during import would otherwise vanish, and the user
    would see the app simply not start. Anything that escapes is written to
    `%LOCALAPPDATA%\\MoodleHermes\\logs\\fatal.log` before the process exits non-zero, because a
    support report needs a file to read, not a blank window.
"""
from __future__ import annotations

import os
import sys
import traceback
from pathlib import Path


def _fatal_log_path() -> Path:
    """The app's log directory, resolved without importing anything that could be the problem."""
    local = os.environ.get("LOCALAPPDATA")
    if local:
        base = Path(local) / "MoodleHermes"
    elif sys.platform.startswith("win"):
        base = Path.home() / "AppData" / "Local" / "MoodleHermes"
    else:
        base = Path.home() / ".local" / "share" / "MoodleHermes"
    return base / "logs" / "fatal.log"


def write_fatal(text: str) -> Path | None:
    """Append a crash report. Never raises: a failure to log must not mask the original failure."""
    path = _fatal_log_path()
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("a", encoding="utf-8") as handle:
            handle.write(text.rstrip() + "\n\n")
        return path
    except OSError:
        return None


def main(argv: list[str] | None = None) -> int:
    """No arguments opens the window; any argument is a CLI command (`selftest`, `where`, ...)."""
    argv = list(sys.argv[1:] if argv is None else argv)
    try:
        if argv:
            from moodle_hermes.__main__ import main as cli_main

            return cli_main(argv)

        from moodle_hermes.app.main import main as gui_main

        return gui_main([])
    except SystemExit as exc:                 # argparse's --help and a CLI error path
        return int(exc.code or 0)
    except BaseException:
        path = write_fatal(traceback.format_exc())
        if path is not None and sys.stderr is not None:
            print(f"crashed; report written to {path}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
