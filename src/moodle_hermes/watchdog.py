"""Stopping a run that is stuck, without losing the manifest.

Playwright's sync API is thread-affine and a blocked `download.path()` / `save_as()` has no deadline:
`ctx.close()` from another thread cannot interrupt it (measured — it raises "Cannot switch to a
different thread"). Killing the browser processes does interrupt it, in ~2 s, with
`TargetClosedError`.

So a cancel is two things at once:
  1. a flag the run polls between files (the cheap, orderly path), and
  2. if a transfer is actually in flight, a kill of the browser tree (the only thing that unblocks it).

Two rules make that kill safe, and both exist because of a Windows bug found after Phase 1:

  * the process table comes from psutil, not /proc. /proc does not exist on Windows, so the Linux
    reader returned [] there and a cancel killed nothing at all;
  * a process is ours only if its command line carries OUR --user-data-dir. Being "new since we
    started" is not enough on Windows, where the user's own Brave may well have started in the same
    minute. A name match is not enough either: `brave.exe` is the user's browser too.
"""
from __future__ import annotations

import os
import threading
import time
from typing import Callable

# How often the watchdog looks at the download progress while a transfer is running.
WATCHDOG_TICK_S = 0.5

# psutil's first call builds its cache over every process; it is not needed for this job.
Table = dict[int, tuple[int, str]]     # pid -> (ppid, command line)


def _normalise(text: str) -> str:
    """Compare paths the way Windows hands them back: `\\` and `/` are the same, case is not."""
    return (text or "").replace("\\", "/").rstrip("/").lower()


def _table() -> Table:
    """pid -> (ppid, cmdline) for every process we can see, on any OS.

    psutil answers this on Windows (via its own native calls) and on Linux, so nothing here reads
    /proc. A process that dies mid-walk raises NoSuchProcess; it is skipped, not fatal.
    """
    import psutil

    out: Table = {}
    for proc in psutil.process_iter(["pid", "ppid", "cmdline"]):
        try:
            info = proc.info
            pid = int(info["pid"])
            ppid = int(info["ppid"] or 0)
            cmdline = info.get("cmdline") or []
            out[pid] = (ppid, " ".join(cmdline) if isinstance(cmdline, list) else str(cmdline))
        except (psutil.NoSuchProcess, psutil.AccessDenied, TypeError, ValueError):
            continue
    return out


def descendants(pid: int | None = None, table: Table | None = None) -> list[int]:
    """Every process below `pid`, deepest included. Works on Windows and on Linux."""
    pid = os.getpid() if pid is None else pid
    table = _table() if table is None else table
    children: dict[int, list[int]] = {}
    for child, (parent, _cmdline) in table.items():
        children.setdefault(parent, []).append(child)
    out: list[int] = []
    stack = [pid]
    seen = {pid}
    while stack:
        current = stack.pop()
        for child in children.get(current, []):
            if child in seen:          # a pid table read while processes fork can contain a cycle
                continue
            seen.add(child)
            out.append(child)
            stack.append(child)
    return out


def carries_marker(cmdline: str, marker: str) -> bool:
    """True when this command line belongs to the browser we launched on OUR profile.

    The marker is the full `--user-data-dir` path. Chromium passes it to the browser process and
    to every child, so a child (which has no `--user-data-dir` of its own on some versions) is
    still identified by descent, and the user's own browser — same executable, other profile —
    never matches.
    """
    needle = _normalise(marker)
    return bool(needle) and needle in _normalise(cmdline)


def browser_processes(before: set[int], marker: str, table: Table | None = None,
                      root: int | None = None) -> list[int]:
    """The browser we launched and its descendants — the only processes a kill may touch.

    Two locks, both required:
      * it appeared below us after `before` was taken, and
      * its command line carries our own --user-data-dir (or it descends from one that does).

    Neither lock alone is enough. `before` alone misses nothing on Linux but cannot tell our
    browser from one the user opened a second later; the marker alone would match a browser the
    user already had open on the same profile path (a second run of the app).

    `root` defaults to this process. It exists so the selection rules can be exercised against a
    hand-written process table, on any OS, without spawning a browser.
    """
    table = _table() if table is None else table
    children = descendants(pid=root, table=table)
    fresh = {pid for pid in children if pid not in before}

    if not fresh:                     # nothing was launched: not an error, just nothing to kill
        return []
    selected: set[int] = set()
    for pid in fresh:
        parent, cmdline = table.get(pid, (0, ""))
        if carries_marker(cmdline, marker):
            selected.add(pid)
            selected.update(child for child in children if child not in before
                            and _descends_from(child, pid, table))
    return sorted(selected)


def _descends_from(pid: int, ancestor: int, table: Table, limit: int = 64) -> bool:
    """Climb the parent chain. Bounded, because a table read mid-fork can contain a cycle."""
    seen = 0
    current = table.get(pid, (0, ""))[0]
    while current and seen < limit:
        if current == ancestor:
            return True
        current = table.get(current, (0, ""))[0]
        seen += 1
    return False


def kill_tree(pids: list[int], on_kill: Callable[[int], None] | None = None) -> int:
    """Kill the given processes with psutil: children first, then the parent. Any OS.

    psutil.kill() is SIGKILL on POSIX and TerminateProcess on Windows, so no `signal.SIGKILL`
    (which does not exist on Windows) is ever referenced. A pid that is already gone, or that we
    are not allowed to touch, is skipped: the button and the stall watchdog race by design, and
    the loser of that race must not raise.
    """
    import psutil

    ordered = list(pids)
    killed = 0
    # Deepest last in `ordered` is not guaranteed, so ask psutil for the real depth.
    def depth(pid: int) -> int:
        d, proc = 0, psutil.Process(pid)
        while proc.ppid() and d < 64:
            try:
                proc = psutil.Process(proc.ppid())
            except psutil.Error:
                break
            d += 1
        return d

    try:
        ordered.sort(key=depth, reverse=True)
    except psutil.Error:
        pass
    for pid in ordered:
        try:
            proc = psutil.Process(pid)
            proc.kill()
            if on_kill is not None:
                on_kill(pid)
            killed += 1
        except (psutil.NoSuchProcess, psutil.AccessDenied, ValueError, OSError):
            continue
    return killed



class DownloadWatchdog:
    """Fires when a download stops making progress.

    Call `touch()` whenever bytes arrive; if `timeout_s` passes with no touch, the callback runs
    once. The callback is expected to kill the browser, which is what unblocks the waiting call.
    """

    def __init__(self, timeout_s: float, on_stall, tick_s: float = WATCHDOG_TICK_S):
        self.timeout_s = float(timeout_s)
        self.on_stall = on_stall
        self.tick_s = tick_s
        self._last = time.monotonic()
        self._stop = threading.Event()
        self._fired = threading.Event()
        self._thread: threading.Thread | None = None

    def start(self) -> "DownloadWatchdog":
        self._last = time.monotonic()

        def loop():
            while not self._stop.wait(self.tick_s):
                if self.fired:
                    return
                if time.monotonic() - self._last >= self.timeout_s:
                    self._fired.set()
                    try:
                        self.on_stall()
                    except Exception:
                        pass
                    return

        self._thread = threading.Thread(target=loop, name="mh-download-watchdog", daemon=True)
        self._thread.start()
        return self

    def touch(self) -> None:
        self._last = time.monotonic()

    @property
    def fired(self) -> bool:
        return self._fired.is_set()

    def stop(self) -> None:
        self._stop.set()

    def __enter__(self) -> "DownloadWatchdog":
        return self.start()

    def __exit__(self, *exc) -> None:
        self.stop()


class ProgressWatcher:
    """Watches a file's size and touches a watchdog only while it is still growing.

    A transfer that is slow but alive keeps its watchdog fed; one that has stopped does not.
    """

    def __init__(self, path_getter, watchdog: DownloadWatchdog, tick_s: float = WATCHDOG_TICK_S):
        self._path_getter = path_getter
        self._watchdog = watchdog
        self._tick = tick_s
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None

    def start(self) -> "ProgressWatcher":
        def loop():
            last = -1
            while not self._stop.wait(self._tick):
                try:
                    size = os.path.getsize(self._path_getter() or "")
                except (OSError, TypeError, ValueError):
                    continue          # not created yet: the watchdog is not fed, which is correct
                if size != last:
                    last = size
                    self._watchdog.touch()

        self._thread = threading.Thread(target=loop, name="mh-progress", daemon=True)
        self._thread.start()
        return self

    def stop(self) -> None:
        self._stop.set()

    def __enter__(self) -> "ProgressWatcher":
        return self.start()

    def __exit__(self, *exc) -> None:
        self.stop()
