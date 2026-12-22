"""The two engine rules a targeted run depends on, with no browser involved.

  * the polite delay belongs to requests. A cache-hit skip, an md5 we already hold and a URL rule
    are local decisions that cost no round trip, so sleeping after them only made a re-run as slow
    as a first run.
  * a targeted run downloads the URLs it was given and reads no course page, no section and no
    module - which is the whole point of not crawling twice.
"""
from __future__ import annotations

import json

from moodle_hermes.config import defaults
from moodle_hermes.engine import pull

class _Clock:
    """Records the sleeps the engine asks for, without waiting."""

    def __init__(self):
        self.slept: list[float] = []

    def __call__(self, seconds):
        self.slept.append(seconds)


class _Boom:
    """A page that fails the test if anything asks it to read a course."""

    def goto(self, *a, **k):
        raise AssertionError(f"the targeted path must not navigate: {a}")

    def evaluate(self, *a, **k):
        raise AssertionError(f"the targeted path must not evaluate: {a}")

    def wait_for_selector(self, *a, **k):
        raise AssertionError("the targeted path must not read a page")


def test_no_polite_delay_on_anything_that_made_no_request(monkeypatch):
    """A cache-hit skip is a local md5/last-modified decision; sleeping after it is pure latency."""
    clock = _Clock()
    monkeypatch.setattr(pull.time, "sleep", clock)
    for action in ("skipped", "unchanged", "duplicate", "already-saved", "error"):
        pull.sleep_between(action, 0.3)
    assert clock.slept == [], clock.slept
    for action in ("downloaded", "revised", "would-download"):
        pull.sleep_between(action, 0.3)
    assert len(clock.slept) == 3, clock.slept
    assert all(0.24 <= s <= 0.36 for s in clock.slept), clock.slept


def test_a_zero_delay_still_never_sleeps(monkeypatch):
    """`--delay 0` must not reach time.sleep(0) in a loop either."""
    clock = _Clock()
    monkeypatch.setattr(pull.time, "sleep", clock)
    for action in ("downloaded", "revised", "skipped"):
        pull.sleep_between(action, 0)
    assert clock.slept == []


def test_targeted_sync_downloads_only_the_named_urls(tmp_path, monkeypatch):
    """The fast path fetches the preview's URLs and reads no course page at all."""
    from moodle_hermes.config import defaults

    cfg = defaults()
    cfg["routing"]["TST"] = "Test Class"
    pull.configure(cfg=cfg, uni_root=tmp_path, profile=tmp_path.parent / "profile")
    pulled: list[str] = []

    def fake_grab(page, url, where, dry, section, **kwargs):
        pulled.append(url)
        return {"action": "downloaded", "url": url, "name": url.rsplit("/", 1)[-1], "md5": "x",
                "bytes": 10, "section": section}

    monkeypatch.setattr(pull, "grab", fake_grab)
    monkeypatch.setattr(pull, "write_links_doc", lambda *a, **k: None)
    entries = pull._seed_from_targets({
        "https://x/pluginfile.php/1/a.pdf": {"course": "TST - Test Course", "name": "a.pdf"},
        "https://x/pluginfile.php/1/b.pdf": {"course": "TST - Test Course", "name": "b.pdf"},
    }, {})
    assert len(entries) == 1, entries
    assert len(entries[0]["files"]) == 2

    entry = pull._sync_targets(_Boom(), entries[0], dry=False, cache={}, refresh=False, delay=0)
    assert pulled == ["https://x/pluginfile.php/1/a.pdf", "https://x/pluginfile.php/1/b.pdf"]
    assert entry["downloaded"] == 2 and entry["found"] == 2, entry


def test_the_targeted_path_seeds_a_section_folder_from_the_previous_manifest(tmp_path, monkeypatch):
    """A file the last run recorded under a section is fetched into that section's folder."""
    from moodle_hermes.config import defaults

    cfg = defaults()
    cfg["routing"]["TST"] = "Test Class"
    pull.configure(cfg=cfg, uni_root=tmp_path, profile=tmp_path.parent / "profile")
    (tmp_path / ".hermes").mkdir(parents=True, exist_ok=True)
    pull.SYNC_JSON.write_text(json.dumps({"courses": [{
        "name": "TST - Test Course", "class": "TST",
        "files": [{"section": "T2", "url": "https://x/pluginfile.php/1/a.pdf"}]}]}), encoding="utf-8")

    entries = pull._seed_from_targets({"https://x/pluginfile.php/1/a.pdf": {"course": "TST - Test Course"}}, {})
    where = entries[0]["files"][0]["_where"]
    assert where["dest"].name.endswith("T2"), where["dest"]


def test_a_target_with_no_known_course_is_dropped_not_guessed(tmp_path):
    """Better to fetch nothing than to file a stranger's file into an unrelated class folder."""
    from moodle_hermes.config import defaults

    cfg = defaults()
    pull.configure(cfg=cfg, uni_root=tmp_path, profile=tmp_path.parent / "profile")
    assert pull._seed_from_targets({"https://x/pluginfile.php/1/a.pdf": {}}, {}) == []
