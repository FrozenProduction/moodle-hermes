"""Where Moodle Hermes keeps its files, and how it keeps them inside a root.

Two jobs, no more:

    app_dirs()   the three platform directories the brief names
    safe_join()  a path that is provably inside a root, or an exception

Nothing here knows about Moodle, config or the browser.
"""
from __future__ import annotations

import os
import re
from dataclasses import dataclass
from pathlib import Path

APP_NAME = "MoodleHermes"

# Windows refuses these as a file stem, in every directory, with any extension.
RESERVED_STEMS = ({"CON", "PRN", "AUX", "NUL"}
                  | {f"COM{i}" for i in range(1, 10)}
                  | {f"LPT{i}" for i in range(1, 10)})


class PathEscape(Exception):
    """A path that would have left its root. Never caught to continue: caught to refuse and log."""


@dataclass(frozen=True)
class AppDirs:
    """config/ is roaming, everything else is local. All three are MoodleHermes-owned."""

    config: Path          # %APPDATA%\MoodleHermes
    data: Path            # %LOCALAPPDATA%\MoodleHermes
    logs: Path            # %LOCALAPPDATA%\MoodleHermes\logs
    profile: Path         # %LOCALAPPDATA%\MoodleHermes\browser-profile

    @property
    def config_file(self) -> Path:
        return self.config / "config.json"


def app_dirs() -> AppDirs:
    from platformdirs import PlatformDirs

    config = Path(PlatformDirs(APP_NAME, appauthor=False, roaming=True).user_config_dir)
    data = Path(PlatformDirs(APP_NAME, appauthor=False).user_data_dir)
    return AppDirs(config=config, data=data, logs=data / "logs",
                   profile=data / "browser-profile")


@dataclass(frozen=True)
class UniPaths:
    """Everything inside the chosen uni tree. One place decides the spelling of each name."""

    root: Path

    @property
    def staging(self) -> Path:
        return self.root / "_INBOX" / "_MOODLE"

    @property
    def inbox(self) -> Path:
        return self.root / "_INBOX"

    @property
    def classes(self) -> Path:
        return self.root / "classes"

    @property
    def hermes(self) -> Path:
        return self.root / ".hermes"

    @property
    def sync_json(self) -> Path:
        return self.hermes / "moodle-sync.json"

    @property
    def cache_json(self) -> Path:
        return self.hermes / "moodle-cache.json"

    @property
    def courses_json(self) -> Path:
        return self.hermes / "moodle-courses.json"

    @property
    def file_last_json(self) -> Path:
        return self.hermes / "moodle-file-last.json"

    @property
    def inspect_dir(self) -> Path:
        return self.hermes / "moodle-inspect"

    @property
    def downloads(self) -> Path:
        """Playwright's throwaway download target. Deliberately NOT inside the profile."""
        return self.root / ".moodle-downloads"

    def class_dir(self, folder: str) -> Path:
        return self.classes / folder / "moodle"

    def relative(self, path: Path) -> str:
        """A manifest path: relative to the root, always forward slashes."""
        try:
            return str(Path(path).relative_to(self.root)).replace("\\", "/")
        except ValueError:
            return str(path).replace("\\", "/")


def safe_join(root: Path, *parts: str | os.PathLike[str]) -> Path:
    """`root/parts...`, resolved, and refused unless it is still under `root`.

    Components are sanitised first (a separator or control character inside one becomes `_`), then
    the result is resolved so a symlink cannot be used to step outside. Every write the engine
    makes goes through here, which is the point: the check is at the last trusted moment, not at
    the callers. Use this for NAMES that came from Moodle.
    """
    base = Path(root).expanduser().resolve()
    cleaned: list[str] = []
    for part in parts:
        text = str(part)
        text = text.replace("\\", "/")
        text = re.sub(r"[/\x00-\x1f]+", "_", text).strip()
        if text in ("", ".", ".."):
            continue
        cleaned.append(text)
    if not cleaned:
        return base
    target = base.joinpath(*cleaned)
    resolved = target.resolve()
    if resolved != base and not resolved.is_relative_to(base):
        raise PathEscape(f"{target} resolves outside {base}")
    return resolved


def resolve_relative(root: Path, relative: str) -> Path:
    """A CONFIGURED path, relative to `root`, with its separators honoured.

    Different job from `safe_join`: `estagio/2026-...md` is meant to be two components, not one
    flattened name. Traversal is refused outright rather than sanitised, because a config rule that
    says `..` is a mistake worth reporting, not silently rewriting.
    """
    base = Path(root).expanduser().resolve()
    text = str(relative or "").replace("\\", "/").strip()
    if not text:
        raise PathEscape("empty path")
    parts = [p for p in text.split("/") if p not in ("", ".")]
    if any(p == ".." for p in parts):
        raise PathEscape(f"{relative!r} contains a parent reference")
    if text.startswith("/") or re.match(r"^[A-Za-z]:", text):
        raise PathEscape(f"{relative!r} is not a relative path")
    target = base.joinpath(*parts).resolve()
    if target != base and not target.is_relative_to(base):
        raise PathEscape(f"{target} resolves outside {base}")
    return target


def sanitize_name(name: str, max_stem: int = 150, max_ext: int = 12) -> str:
    """A filename a Windows profile can hold. v1's exact rule, kept byte for byte.

    Separators and control characters become spaces, the stem is cut at 150 and the extension
    at 12 (`stem[:150] + ext`), a reserved stem gets a leading underscore, and an empty name
    becomes "file". The length rule is deliberately stem-only: changing it would rename files
    already on disk and break md5 de-duplication and revision continuity.
    """
    from urllib.parse import unquote

    n = re.sub(r'[\\/:*?"<>|\x00-\x1f]', " ", unquote(name or "")).strip().strip(".")
    n = re.sub(r"\s+", " ", n)
    stem, dot, ext = n.rpartition(".")
    if not dot:
        stem, ext = n, ""
    if stem.upper() in RESERVED_STEMS:
        stem = "_" + stem
    stem = stem.strip() or "file"
    return stem[:max_stem] + (dot + ext[:max_ext] if dot else "")


def sanitize_folder(text: str, width: int = 70) -> str:
    """v1's `folder_name()`: a course or section title as a folder, cut at a word boundary."""
    t = re.sub(r'[\\/:*?"<>|\x00-\x1f]', " ", text or "")
    t = re.sub(r"\s+", " ", t).strip().strip(".")
    if len(t) > width:
        cut = t[:width]
        t = cut[:cut.rfind(" ")] if " " in cut else cut
    return t.strip() or "section"


def normalize_uni_root(path: Path) -> tuple[Path, bool]:
    """Snap an accidental `_INBOX` or `_INBOX/_MOODLE` pick back to its parent uni tree.

    Returns `(root, corrected)`. Only adjusts when the parent already looks like a uni root
    (contains `classes/` or `.hermes/`), so an unrelated folder is never moved unexpectedly.
    """
    p = Path(path).expanduser()
    name_up = p.name.upper()
    if name_up == "_MOODLE" and p.parent.name.upper() == "_INBOX":
        candidate = p.parent.parent
        if (candidate / "classes").is_dir() or (candidate / ".hermes").is_dir():
            return candidate, True
    elif name_up == "_INBOX":
        candidate = p.parent
        if (candidate / "classes").is_dir() or (candidate / ".hermes").is_dir():
            return candidate, True
    return p, False


def discover_uni_roots(extra: list[Path] | None = None) -> list[Path]:
    """Candidate uni trees, best first. No path is hardcoded: a tree is recognised by its shape.

    Something that has `classes/`, `_INBOX/` or `.hermes/` is a Hermes uni tree wherever it lives.
    Used only to pre-fill a picker — the user always confirms.
    """
    def looks_like_uni(p: Path) -> bool:
        try:
            return p.is_dir() and any((p / m).exists() for m in ("classes", "_INBOX", ".hermes"))
        except OSError:
            return False

    seen: list[Path] = []
    roots: list[Path] = []
    if extra:
        roots += [Path(p) for p in extra]
    env = os.environ.get("MOODLE_UNI")
    if env:
        roots.append(Path(env))
    here = Path.cwd()
    roots += [here / "uni", here] + list(here.parents[:2])
    for candidate in roots:
        try:
            resolved = candidate.expanduser().resolve()
        except OSError:
            continue
        if resolved not in seen and looks_like_uni(resolved):
            seen.append(resolved)
    return seen
