"""Only the browser we launched may die, and it must die on every OS.

The v1 bug this pins: `descendants()` read /proc, which does not exist on Windows, so it always
returned [] there and a cancel killed nothing; and `signal.SIGKILL` does not exist on Windows at
all. Both failures are invisible on Linux, so these tests never trust the platform: they build the
process tree by hand for the selection logic, and they use real processes plus a decoy that stands
in for the user's own browser for the kill itself.
"""
from __future__ import annotations

import subprocess
import sys
import time
from pathlib import Path

import pytest

from moodle_hermes import watchdog

# A decoy is a process of the SAME executable with a DIFFERENT profile: that is what the user's
# personal Brave/Chrome/Edge looks like from here. It must survive every kill we make.
SLEEP = "import time; time.sleep(120)"
SPAWN_A_CHILD = (
    "import subprocess, sys, time; "
    "subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(120)', '--type=renderer']); "
    "time.sleep(120)"
)


def _fake_table(ours: str, theirs: str) -> dict[int, tuple[int, str]]:
    """A process tree by hand: our browser, its children, and the user's own browser beside it."""
    return {
        1: (0, "/sbin/init"),
        100: (1, f"{sys.executable} -m moodle_hermes"),
        200: (100, f"brave.exe --user-data-dir={ours} --disable-gpu"),   # the one we launched
        201: (200, "brave.exe --type=renderer"),                         # its child: no marker
        202: (201, "brave.exe --type=utility"),                          # its grandchild: no marker
        300: (1, f"brave.exe --user-data-dir={theirs}"),                 # the user's own browser
        301: (300, "brave.exe --type=renderer"),                         # ...and its child
        400: (100, "notepad.exe"),                                       # ours, but not a browser
    }


def test_only_the_browser_we_launched_is_selected():
    ours, theirs = "/home/u/.local/share/MoodleHermes/browser-profile", "/home/u/Brave/User Data"
    table = _fake_table(ours, theirs)

    picked = watchdog.browser_processes(before={100}, marker=ours, table=table, root=100)

    assert set(picked) == {200, 201, 202}, picked
    assert 300 not in picked and 301 not in picked, "the user's own browser was selected"
    assert 400 not in picked, "a process that is not a browser was selected"


def test_the_marker_excludes_the_user_browser_even_when_it_looks_new():
    """The `before` set is a second lock, not the only one. A personal browser started in the same
    second as our run must still be safe."""
    ours, theirs = "/home/u/.local/share/MoodleHermes/browser-profile", "/home/u/Brave/User Data"
    table = _fake_table(ours, theirs)

    picked = watchdog.browser_processes(before=set(), marker=ours, table=table, root=100)

    assert set(picked) == {200, 201, 202}, picked
    assert 300 not in picked and 301 not in picked, picked


def test_a_marker_that_matches_nothing_selects_nothing():
    """Better to kill nothing than to kill the wrong thing: a stall then ends as a timeout."""
    table = _fake_table("/home/u/mh/browser-profile", "/home/u/Brave/User Data")

    assert watchdog.browser_processes(before=set(), marker="/home/u/elsewhere",
                                      table=table, root=100) == []


def test_separators_and_case_do_not_hide_our_own_browser():
    """Windows hands the path back with backslashes; a naive compare would miss our own process."""
    table = {100: (1, "chrome.exe"), 200: (100, r"chrome.exe --user-data-dir=C:\Users\U\MH\browser-profile")}

    picked = watchdog.browser_processes(before={100}, marker=r"C:\Users\U\MH\browser-profile",
                                        table=table, root=100)

    assert picked == [200], picked


def test_descendants_are_found_without_proc(tmp_path: Path):
    """The original bug, pinned: this passed on Linux and silently returned [] on Windows."""
    child = subprocess.Popen([sys.executable, "-c", SLEEP])
    try:
        pids = watchdog.descendants()
        assert child.pid in pids, f"our own child {child.pid} was not listed: {pids}"
    finally:
        child.kill()
        child.wait()


@pytest.fixture
def tree(tmp_path: Path):
    """A real pair of browsers: ours (with a child) and a decoy (with a child) beside it."""
    ours = str(tmp_path / "browser-profile")
    theirs = str(tmp_path / "personal-profile")
    before = set(watchdog.descendants())

    mine = subprocess.Popen([sys.executable, "-c", SPAWN_A_CHILD, f"--user-data-dir={ours}"])
    decoy = subprocess.Popen([sys.executable, "-c", SPAWN_A_CHILD, f"--user-data-dir={theirs}"])

    def child_of(pid: int) -> int:
        import psutil
        deadline = time.monotonic() + 10
        while time.monotonic() < deadline:
            kids = psutil.Process(pid).children()
            if kids:
                return kids[0].pid
            time.sleep(0.05)
        raise AssertionError(f"no child appeared below {pid}")

    mine_child = child_of(mine.pid)
    decoy_child = child_of(decoy.pid)
    try:
        yield {"marker": ours, "before": before, "pid": mine.pid, "child": mine_child,
               "decoy": decoy.pid, "decoy_child": decoy_child}
    finally:
        for pid in (mine.pid, mine_child, decoy.pid, decoy_child):
            try:
                import psutil
                psutil.Process(pid).kill()
            except Exception:
                pass


def test_the_kill_leaves_the_users_own_browser_alone(tree):
    selected = watchdog.browser_processes(before=tree["before"], marker=tree["marker"])

    assert tree["pid"] in selected, f"our own browser was not selected: {selected}"
    assert tree["child"] in selected, "a child of our browser was not selected"
    assert tree["decoy"] not in selected, "the decoy (the user's browser) was selected"
    assert tree["decoy_child"] not in selected, "a child of the user's browser was selected"

    watchdog.kill_tree(selected)

    import psutil
    procs = []
    for pid in (tree["pid"], tree["child"]):
        try:
            procs.append(psutil.Process(pid))
        except psutil.NoSuchProcess:
            pass
    if procs:
        psutil.wait_procs(procs, timeout=10)
    assert not psutil.pid_exists(tree["pid"]) or psutil.Process(tree["pid"]).status() == "zombie"
    assert not psutil.pid_exists(tree["child"]), "our browser's child survived the kill"
    assert psutil.pid_exists(tree["decoy"]), "the user's browser was killed"


def test_kill_tree_ignores_pids_that_are_already_gone():
    """Two cancel paths race by design (button and stall watchdog); the loser must not raise."""
    assert watchdog.kill_tree([999_999_991, 999_999_992]) == 0
