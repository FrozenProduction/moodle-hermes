"""The Moodle Hermes command line: sync, courses, login, where, file, selftest.

    python -m moodle_hermes sync --uni-dir C:\\Users\\you\\uni
    python -m moodle_hermes where --uni-dir /tmp/mh-fake-uni

The CLI never files on its own: `file` is its own command, exactly as the brief requires.
"""
from __future__ import annotations

import argparse
import sys
from pathlib import Path

from . import config as cfg_mod
from .engine import pull
from .paths import AppDirs, UniPaths, app_dirs


def _load_config(args) -> tuple[dict, str | None, AppDirs]:
    dirs = app_dirs()
    cfg, notice = cfg_mod.load(dirs.config_file)
    if notice:
        print(f"  ! {notice}")
    return cfg, notice, dirs


def _resolve_root(cfg: dict, args) -> Path:
    root, why = cfg_mod.resolve_uni_root(cfg, getattr(args, "uni_dir", None))
    if root is None:
        print("No uni folder is configured.\n"
              "  pass --uni-dir PATH, set MOODLE_UNI, or choose a folder in the app.")
        raise SystemExit(2)
    if not root.exists():
        print(f"  ! the uni folder does not exist: {root}")
        raise SystemExit(2)
    if why:
        print(f"  uni: {root}   [{why}]")
    return root


def _bind(cfg: dict, args, dirs: AppDirs) -> Path:
    root = _resolve_root(cfg, args)
    bound = pull.configure(cfg=cfg, uni_root=root, profile=dirs.profile)
    if getattr(args, "delay", None) is not None:
        pull.DELAY_S = float(args.delay)
    if getattr(args, "year", None):
        pull.YEAR = args.year
    return Path(bound["uni"])


def cmd_gui(cfg: dict, args, dirs: AppDirs) -> int:
    """Open the desktop window. A missing pywebview is a clear message, not a traceback."""
    from .app import main as app_main

    return app_main.main([])


def cmd_where(cfg: dict, args, dirs: AppDirs) -> int:
    """Every path the tool would touch, resolved. Read-only, works without a browser or a login."""
    root = _bind(cfg, args, dirs)
    p = UniPaths(root)
    rows = [
        ("uni root", root),
        ("staging (new files land here)", p.staging),
        ("classes (read only)", p.classes),
        ("sync manifest", p.sync_json),
        ("url cache", p.cache_json),
        ("course inventory", p.courses_json),
        ("browser downloads (temp)", p.downloads),
        ("browser profile", dirs.profile),
        ("config", dirs.config_file),
        ("logs", dirs.logs),
    ]
    print()
    for label, path in rows:
        exists = "" if path.exists() else "   (missing)"
        print(f"  {label:32} {path}{exists}")
    print(f"\n  moodle base                      {pull.MOODLE or '(unset)'}")
    print(f"  idp hosts                        {', '.join(pull.IDP_HOSTS) or '(none)'}")
    print(f"  academic year                    {pull.YEAR or pull.academic_year()}")
    print(f"  delay between requests           {pull.DELAY_S}s")
    print(f"  sync.auto_file                   {bool((cfg.get('sync') or {}).get('auto_file'))}"
          "   (the CLI never files on its own)")
    for name, folder in (cfg.get("routing") or {}).items():
        print(f"  routing {name:8} -> {folder}")
    name, exe = pull.found_browser(
        (cfg.get("browser") or {}).get("preferred", "auto"),
        (cfg.get("browser") or {}).get("executable"))
    print(f"  browser                          {name or '(none found)'} {exe}")
    return 0


def cmd_selftest(cfg: dict, args, dirs: AppDirs) -> int:
    """The engine's offline checks. No config, no root, no browser needed."""
    return pull.selftest()


def cmd_file(cfg: dict, args, dirs: AppDirs) -> int:
    """File the inbox into the class tree. Separate on purpose: a sync never files."""
    from .engine import filing

    root = _bind(cfg, args, dirs)
    dry = bool(getattr(args, "dry_run", False))
    filing.configure(cfg=cfg, uni_root=root, dry=dry)
    return filing.main(["--dry-run"] if dry else [])


def _browser_command(cfg, args, dirs, which: str) -> int:
    root = _bind(cfg, args, dirs)
    import threading

    stop = threading.Event()
    pull.CANCEL = stop
    sync_playwright = pull.need_playwright()
    if which == "login":
        return pull.cmd_login(sync_playwright)
    if which == "courses":
        return pull.cmd_courses(sync_playwright)
    if which == "inspect":
        # v1's moodle-inspect.bat: dump the markup the site really serves, so a broken selector is
        # fixed from evidence. Read-only, and it writes only under uni/.hermes/moodle-inspect/.
        return pull.cmd_inspect(sync_playwright)
    return pull.cmd_sync(
        sync_playwright,
        only=[t for t in (getattr(args, "only", "") or "").split(",") if t.strip()] or None,
        dry=bool(getattr(args, "dry_run", False)),
        delay=getattr(args, "delay", None) or pull.DELAY_S,
        refresh=bool(getattr(args, "refresh", False)))


def build_parser() -> argparse.ArgumentParser:
    from . import APP_NAME, __version__

    ap = argparse.ArgumentParser(prog="moodle-hermes",
                                 description="Pull Moodle material into a structured uni/ folder.")
    ap.add_argument("-V", "--version", action="version", version=f"{APP_NAME} {__version__}")
    ap.add_argument("command", nargs="?", default="sync",
                    choices=("sync", "courses", "login", "where", "file", "inspect", "selftest", "gui"),
                    help="what to do (default: sync; \"gui\" opens the desktop window)")
    ap.add_argument("--uni-dir", dest="uni_dir", default=None,
                    help="the uni/ folder to work in (wins over MOODLE_UNI and the default profile)")
    ap.add_argument("--only", default="", help="with sync: comma-separated UCs, e.g. ALG,NET")
    ap.add_argument("--dry-run", action="store_true", help="list what would happen, write nothing")
    ap.add_argument("--delay", type=float, default=None, help="seconds between requests (0-10)")
    ap.add_argument("--refresh", action="store_true", help="ignore the url cache and re-fetch")
    ap.add_argument("--year", default=None, help="force the academic-year folder, e.g. 2627")
    return ap


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    cfg, _notice, dirs = _load_config(args)
    handlers = {"where": cmd_where, "selftest": cmd_selftest, "file": cmd_file, "gui": cmd_gui}
    if args.command in handlers:
        return handlers[args.command](cfg, args, dirs)
    return _browser_command(cfg, args, dirs, args.command)


if __name__ == "__main__":
    sys.exit(main())
