#!/usr/bin/env python3
"""File what a sync staged in _INBOX/_MOODLE into the class folders.

    python -m moodle_hermes file --dry-run     # show the plan, change nothing
    python -m moodle_hermes file               # apply

Rules (unchanged from v1)
  - A file whose md5 already exists anywhere in the tree (classes/, the extra md5 roots) is DROPPED,
    never filed twice. That is how the sync's re-downloads get cleaned up.
  - Never overwrite silently: a same-name file with different bytes is a TEACHER REVISION; the old
    copy moves to that class's moodle/_source/revisoes-<date>/ and the new one takes the name. An
    archive copy is never overwritten.
  - 00-LINKS.md / 01-TEXTOS.md are generated indexes, not teacher originals: 00-LINKS.md becomes the
    class's moodle/00-LINKS.md (the table of links he may need, with the decks) and 01-TEXTOS.md becomes
    moodle/_source/00-TEXTOS.md (the raw page dump). Both overwritten on every run.
  - Installers and his own uploads are not worth keeping: dropped.
  - A course with no folder under classes/ WAITS in the inbox; it is never dropped.
Nothing is deleted: drops land in _INBOX/_nao-guardar-<date>/ for him to purge.

The rules that used to be literals here - SPECIAL_DOCS, the extra md5 roots, the drop patterns - now
come from config. `configure()` is the only writer; every name keeps its v1 spelling so the logic
below is the same code that already worked.
"""
from __future__ import annotations

import datetime
import hashlib
import json
import os
import re
import shutil
import sys
from pathlib import Path

from ..paths import UniPaths, resolve_relative, safe_join
from . import pull

# --- the seams ---------------------------------------------------------------------------------
TODAY = datetime.date.today().isoformat()
DRY = False
UNI: Path = Path(".")
STAGING: Path = Path("_INBOX/_MOODLE")
DROP_DIR: Path = Path("_INBOX/_nao-guardar-today")
SYNC_JSON: Path = Path(".hermes/moodle-sync.json")
FILE_LAST_JSON: Path = Path(".hermes/moodle-file-last.json")
INDEX_NAMES = {"00-LINKS.md": "00-LINKS.md", "01-TEXTOS.md": "00-TEXTOS.md"}
SPECIAL_DOCS: dict = {}
DEST_OVERRIDES: list = []
NOT_WORTH: tuple[str, ...] = ()
IGNORE_COURSES: tuple[str, ...] = ()
SKIP_OWN_SUBMISSIONS: bool = False
EXTRA_ROOTS: tuple[str, ...] = ()
INDEX_ROOTS: list[Path] = []
_configured = False


def configure(*, cfg: dict | None = None, uni_root: Path | str | None = None,
              dry: bool = False, today: str | None = None) -> dict:
    """Bind the filer to a config and a uni root. Idempotent; called once before any work."""
    global UNI, STAGING, DROP_DIR, SYNC_JSON, FILE_LAST_JSON, SPECIAL_DOCS, DEST_OVERRIDES
    global NOT_WORTH, IGNORE_COURSES, SKIP_OWN_SUBMISSIONS, EXTRA_ROOTS, INDEX_ROOTS, TODAY, DRY, _configured

    from .. import config as _config

    cfg = cfg if cfg is not None else _config.defaults()
    root = Path(uni_root or (cfg.get("profiles") or [{}])[0].get("uni_root") or ".")
    paths = UniPaths(root.expanduser())
    TODAY = today or TODAY
    DRY = dry

    UNI = paths.root
    STAGING = paths.staging
    DROP_DIR = paths.inbox / f"_nao-guardar-{TODAY}"
    SYNC_JSON = paths.sync_json
    FILE_LAST_JSON = paths.file_last_json

    sync = cfg.get("sync") or {}
    NOT_WORTH = tuple(sync.get("skip_url_patterns") or [])
    IGNORE_COURSES = tuple(sync.get("ignore_courses") or [])
    SKIP_OWN_SUBMISSIONS = bool(sync.get("skip_own_submissions", False))
    EXTRA_ROOTS = tuple(sync.get("extra_md5_roots") or [])
    filing = cfg.get("filing") or {}
    DEST_OVERRIDES = list(filing.get("dest_overrides") or [])

    # {course folder name: {"01-TEXTOS.md": <absolute dest>}}, resolved once, inside the root.
    SPECIAL_DOCS = {}
    for rule in filing.get("special_docs") or []:
        try:
            dest = resolve_relative(UNI, (rule.get("dest") or "").replace("{today}", TODAY))
        except Exception as exc:
            print(f"  ! ignored filing rule {rule.get('dest')!r}: {exc}")
            continue
        SPECIAL_DOCS.setdefault(rule.get("match", ""), {})[rule.get("from", "")] = dest

    # Only where material lives: the whole classes/ tree holds builds and a git repo.
    roots = [*sorted(UNI.glob("classes/*/moodle"))]
    for extra in EXTRA_ROOTS:
        try:
            roots.append(resolve_relative(UNI, extra))
        except Exception as exc:
            print(f"  ! ignored md5 root {extra!r}: {exc}")
    INDEX_ROOTS = roots
    _configured = True
    return {"uni": str(UNI), "staging": str(STAGING), "rules": len(SPECIAL_DOCS)}


def _ensure_configured() -> None:
    """A direct call (tests, one-off) still works: bind the defaults rather than crash."""
    if not _configured:
        configure()


def _override_for(course_folder: str) -> str:
    """A folder from config's filing.dest_overrides, for a course the UC guess would miss.

    Matched case-insensitively on the staged folder name, because folder_name() cuts titles at 70
    characters and the tail of a long course name is exactly what disappears.
    """
    hay = course_folder.strip().lower()
    for rule in DEST_OVERRIDES:
        needle = (rule.get("match") or "").strip().lower()
        if needle and needle in hay:
            return (rule.get("dest") or "").strip().strip("/")
    return ""


def md5(path: Path) -> str:
    h = hashlib.md5()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def build_index() -> dict[str, Path]:
    """md5 -> first path, over everything we already keep."""
    seen: dict[str, Path] = {}
    for root in INDEX_ROOTS:
        if not root.is_dir():
            continue
        for f in root.rglob("*"):
            if f.is_file() and f.suffix.lower() != ".md":
                try:
                    seen.setdefault(md5(f), f)
                except OSError:
                    continue
    return seen


def free_path(folder: Path, name: str) -> Path:
    """A path in `folder` that does not exist yet - an archive copy is never overwritten.

    Two sections can hold a file with the same name, and a second revision can arrive the same day;
    both used to land on the same `revisoes-<date>/<name>` and one of them was lost (audit 09/11).
    """
    target = folder / name
    if not target.exists():
        return target
    stem, ext = os.path.splitext(name)
    n = 2
    while (folder / f"{stem}__{n}{ext}").exists():
        n += 1
    return folder / f"{stem}__{n}{ext}"


def _index_content_digest(path: Path) -> str:
    """Hash a generated index ignoring its volatile extraction-timestamp line and trailing spaces."""
    lines = path.read_text(encoding="utf-8", errors="replace").splitlines()
    cleaned = [
        line.rstrip()
        for line in lines
        if not re.match(r"^(?:Texto extra[ií]do|Updated)\s+\d{4}-\d{2}-\d{2}", line)
    ]
    return hashlib.md5("\n".join(cleaned).encode("utf-8")).hexdigest()


def archive_snapshot(target: Path) -> Path:
    """Keep the dump being replaced, dated by the extraction time INSIDE the file.

    `_source/snapshots/2026-11-10-00-TEXTOS.md` - the date comes from the file's own
    "Texto extraído YYYY-MM-DD" / "Updated YYYY-MM-DD" line, not from mtime (a Windows copy
    preserves the source's time), so a snapshot is never filed under the wrong day.

    Without this, every sync overwrote 00-TEXTOS.md and the previous week's page dump - the only
    record of what a teacher had posted before they edited it - was gone (found on a live run).
    An archive copy is never overwritten: `free_path()` appends `__2` on a same-day repeat.
    """
    text = target.read_text(encoding="utf-8", errors="replace")[:800]
    m = re.search(r"(\d{4}-\d{2}-\d{2})", text)
    stamp = m.group(1) if m else TODAY
    folder = target.parent / "snapshots"
    folder.mkdir(parents=True, exist_ok=True)
    return Path(shutil.copy2(target, free_path(folder, f"{stamp}-{target.name}")))


def move(src: Path, dst: Path) -> list[dict]:
    """Move with md5 verification. Returns the report rows."""
    rows = []
    digest = md5(src)
    if DRY:
        return [{"what": "would-move", "from": src, "to": dst, "size": src.stat().st_size}]
    dst.parent.mkdir(parents=True, exist_ok=True)      # a dry run must create no folder at all
    shutil.move(str(src), str(dst))
    assert md5(dst) == digest, f"md5 changed while moving {src}"
    rows.append({"what": "moved", "from": src, "to": dst, "size": dst.stat().st_size})
    return rows


def main(argv: list[str] | None = None) -> int:
    global DRY
    _ensure_configured()
    prev_dry = DRY
    if argv is not None and "--dry-run" in argv:
        DRY = True
    try:
        return _run_main()
    finally:
        DRY = prev_dry


def _run_main() -> int:
    if not STAGING.is_dir():
        print("nothing staged")
        return 0
    print(f"{'DRY RUN - nothing changes' if DRY else 'APPLYING'}\n")
    known = build_index()
    print(f"index: {len(known)} files already in the tree\n")

    # The staged folder name is folder_name(course) - cut at 70 characters - so a long name can end
    # mid-(ABC (DEG)) and class_folder() then matches nothing. The manifest carries the real folder.
    routes = {}
    try:
        man = json.loads(SYNC_JSON.read_text(encoding="utf-8"))
        for c in man.get("courses", []):
            if c.get("dest"):
                routes[c["dest"].rstrip("/")] = c.get("folder") or pull.class_folder(c.get("name", ""))
    except Exception:
        pass

    report: list[dict] = []
    for course_dir in sorted(p for p in STAGING.iterdir() if p.is_dir()):
        course = course_dir.name
        if any(pull._norm(ig) in pull._norm(course) for ig in IGNORE_COURSES if ig.strip()):
            print(f"--- {course}\n    ignored (ignore_courses) - left untouched\n")
            continue
        rel_dir = str(course_dir.relative_to(UNI)).replace("\\", "/")
        override = _override_for(course)
        if override:
            try:
                if "/" in override:
                    dest = resolve_relative(UNI, override)
                else:
                    dest = UNI / "classes" / override / "moodle"
            except Exception as exc:
                print(f"  ! ignored dest_override {override!r}: {exc}")
                dest = None
        else:
            class_name = routes.get(rel_dir) or pull.class_folder(course)
            dest = UNI / "classes" / class_name / "moodle" if class_name else None
        special = SPECIAL_DOCS.get(course)
        if special is None:
            norm_course = pull._norm(course)
            special = next(
                (docs for key, docs in SPECIAL_DOCS.items()
                 if key and norm_course.startswith(pull._norm(key))),
                {},
            )
        counts = {"filed": 0, "revised": 0, "dropped": 0, "index": 0, "waiting": 0}
        print(f"--- {course}")

        for src in sorted(p for p in course_dir.rglob("*") if p.is_file()):
            name = src.name
            size = src.stat().st_size / 1024

            if name in special:                     # a course that is not a UC but has text he needs
                rows = move(src, special[name])
                report += rows
                counts["filed"] += 1
                print(f"    + {name[:46]:46} -> {special[name].relative_to(UNI)}")
                continue

            if dest is None:
                # No folder under classes/ for this UC: it WAITS in the inbox. Dropping it into
                # _nao-guardar-<date>/ (the folder he is told to delete) lost the material of a new
                # UC the moment filing ran (audit 09/11).
                counts["waiting"] += 1
                print(f"    . {name[:46]:46} fica na _INBOX (sem pasta em classes/ para esta UC)")
                continue

            if name in INDEX_NAMES:      # generated index, overwritten every run
                # 00-LINKS.md is a short table of what the teacher shared as a link instead of a
                # file - he reads it, so it sits at the top with the decks. 01-TEXTOS.md is the raw
                # page dump and stays machinery. Both used to land in _source/, where nobody looked.
                target = dest / ("_source/00-TEXTOS.md" if name == "01-TEXTOS.md" else "00-LINKS.md")
                # The previous dump is the ONLY record of what the page said last week - it is what
                # a diff reads to answer "what is new". Overwriting it silently loses that, so the
                # old copy is archived under the date it was made (audit 18/11/2026).
                # A dry run touches nothing, and an identical dump has nothing worth keeping.
                archived = None
                if target.exists() and not DRY and _index_content_digest(target) != _index_content_digest(src):
                    archived = archive_snapshot(target)
                rows = move(src, target)
                report += rows
                counts["index"] += 1
                print(f"    = {name:20} -> {target.relative_to(UNI)}"
                      + (f" (anterior -> {archived.relative_to(UNI)})" if archived else "")
                      + (f"{' (would overwrite)' if target.exists() and DRY else ''}"))
                continue

            if any(name.startswith(p) for p in NOT_WORTH):
                target_drop = DROP_DIR / course / name
                if not DRY:
                    move(src, target_drop)
                    report.append({"what": "dropped", "from": src, "to": target_drop,
                                   "size": target_drop.stat().st_size})
                else:
                    report.append({"what": "would-drop", "from": src, "to": target_drop,
                                   "size": src.stat().st_size})
                counts["dropped"] += 1
                print(f"    - {name[:46]:46} dropped (installer / his own upload)")
                continue

            digest = md5(src)
            if digest in known:
                target_drop = DROP_DIR / course / name
                if not DRY:
                    move(src, target_drop)
                    report.append({"what": "dropped", "from": src, "to": target_drop,
                                   "size": target_drop.stat().st_size})
                else:
                    report.append({"what": "would-drop", "from": src, "to": target_drop,
                                   "size": src.stat().st_size})
                counts["dropped"] += 1
                print(f"    - {name[:46]:46} dropped (already have it: "
                      f"{known[digest].relative_to(UNI)})")
                continue

            target = dest / name
            if target.exists():
                if md5(target) == digest:
                    report += move(src, DROP_DIR / course / name) if not DRY else []
                    counts["dropped"] += 1
                    print(f"    - {name[:46]:46} dropped (identical copy already filed)")
                    continue
                archive = free_path(dest / "_source" / f"revisoes-{TODAY}", name)
                report += move(target, archive) if not DRY else [
                    {"what": "would-archive", "from": target, "to": archive,
                     "size": target.stat().st_size}]
                report += move(src, target)
                counts["revised"] += 1
                print(f"    ~ {name[:46]:46} REVISED - old copy -> "
                      f"{archive.relative_to(UNI)}")
                continue

            report += move(src, target)
            known[digest] = target
            counts["filed"] += 1
            print(f"    + {name[:46]:46} {size:9.1f} KB -> {target.relative_to(UNI)}")

        if not any(counts.values()):
            print("    (nothing)")
        print(f"    filed {counts['filed']}, revised {counts['revised']}, "
              f"indexes {counts['index']}, dropped {counts['dropped']}"
              + (f", waiting {counts['waiting']}" if counts["waiting"] else "") + "\n")

    drop_prefix = str(DROP_DIR)
    dropped = [r for r in report if r["what"] in ("dropped", "would-drop")]
    archived = [r for r in report if r["what"] in ("would-archive",)]
    moved = [r for r in report
             if r["what"] in ("moved", "would-move") and not str(r["to"]).startswith(drop_prefix)]
    print("=" * 60)
    print(f"filed {len(moved)}  dropped {len(dropped)}  archived (old copies) {len(archived)}")
    print(f"dropped files are in {DROP_DIR.relative_to(UNI)} - "
          f"{'nothing was deleted' if DRY else 'delete that folder when you are happy'}")
    if not DRY:
        FILE_LAST_JSON.parent.mkdir(parents=True, exist_ok=True)
        FILE_LAST_JSON.write_text(
            json.dumps([{k: (str(v.relative_to(UNI)) if isinstance(v, Path) else v)
                         for k, v in r.items()} for r in report], indent=1, ensure_ascii=False),
            encoding="utf-8")
    return 0


if __name__ == "__main__":
    sys.exit(main())
