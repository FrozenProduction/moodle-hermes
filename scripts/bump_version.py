#!/usr/bin/env python3
"""Bump Moodle Hermes's Semantic Version (patch / minor / major) and roll CHANGELOG.md.

Usage:
    python scripts/bump_version.py patch    # 1.1.0 -> 1.1.1
    python scripts/bump_version.py minor    # 1.1.0 -> 1.2.0
    python scripts/bump_version.py major    # 1.1.0 -> 2.0.0
    python scripts/bump_version.py --show   # print current version
"""
from __future__ import annotations

import argparse
import datetime
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
VERSION_FILE = ROOT / "src" / "moodle_hermes" / "_version.py"
CHANGELOG_FILE = ROOT / "CHANGELOG.md"


def read_version() -> str:
    text = VERSION_FILE.read_text(encoding="utf-8")
    m = re.search(r'^__version__\s*=\s*"([^"]+)"', text, re.M)
    if not m:
        raise SystemExit(f"Could not locate __version__ in {VERSION_FILE}")
    return m.group(1)


def compute_next(current: str, part: str) -> str:
    core = current.split("+", 1)[0].split("-", 1)[0]
    major, minor, patch = (int(x) for x in core.split(".")[:3])
    if part == "patch":
        return f"{major}.{minor}.{patch + 1}"
    if part == "minor":
        return f"{major}.{minor + 1}.0"
    if part == "major":
        return f"{major + 1}.0.0"
    raise ValueError(f"Unknown SemVer part: {part}")


def write_version(new_version: str) -> None:
    text = VERSION_FILE.read_text(encoding="utf-8")
    updated, count = re.subn(
        r'^(__version__\s*=\s*)"[^"]+"',
        rf'\1"{new_version}"',
        text,
        count=1,
        flags=re.M,
    )
    if count != 1:
        raise SystemExit("Failed to update __version__ cleanly")
    VERSION_FILE.write_text(updated, encoding="utf-8")


def roll_changelog(new_version: str) -> bool:
    if not CHANGELOG_FILE.is_file():
        return False
    text = CHANGELOG_FILE.read_text(encoding="utf-8")
    today = datetime.date.today().isoformat()
    marker = "## [Unreleased]"
    if marker not in text or f"## [{new_version}]" in text:
        return False
    replacement = f"## [Unreleased]\n\n## [{new_version}] - {today}"
    CHANGELOG_FILE.write_text(text.replace(marker, replacement, 1), encoding="utf-8")
    return True


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Manage Moodle Hermes SemVer releases.")
    ap.add_argument("part", nargs="?", choices=("patch", "minor", "major"),
                    help="SemVer component to increment")
    ap.add_argument("--show", action="store_true", help="Print the current version and exit")
    args = ap.parse_args(argv)

    current = read_version()
    if args.show or not args.part:
        print(current)
        return 0

    nxt = compute_next(current, args.part)
    write_version(nxt)
    rolled = roll_changelog(nxt)
    print(f"Version bumped: {current} -> {nxt}")
    if rolled:
        print(f"Updated {CHANGELOG_FILE.name} with [{nxt}]")
    print(f"\nNext steps:")
    print(f"  git commit -am \"release: v{nxt}\"")
    print(f"  git tag -a v{nxt} -m \"Moodle Hermes v{nxt}\"")
    return 0


if __name__ == "__main__":
    sys.exit(main())
