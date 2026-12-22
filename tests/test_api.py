"""The JS bridge: the surface, the arguments, and the one place a path can leave the app.

These tests are the §3E-4 gate. They exercise the REAL `Api` object pywebview is handed, with the
browser run replaced by a fake, so what passes here is the code that ships.

What is asserted, in order of how much damage a regression would do:
  1. the method surface never grows a generic verb and never returns a secret;
  2. `open_folder` accepts three enum values and nothing else, and refuses a path that resolves
     outside a configured root (including via a symlink);
  3. every argument is validated before it is used - a bad type is refused, not coerced;
  4. a second run cannot start while one is live (`E_BUSY`), and `cancel` reaches the engine;
  5. `report` escapes every Moodle string, because that file is opened in a browser.
"""
from __future__ import annotations

import json
import os
from pathlib import Path

import pytest

from moodle_hermes.app import api as api_mod
from moodle_hermes.app.api import Api


@pytest.fixture
def dirs(tmp_path: Path):
    """A private config/data/log tree, so a test never touches the real %APPDATA%."""
    from moodle_hermes.paths import AppDirs

    config = tmp_path / "config"
    data = tmp_path / "data"
    for path in (config, data, data / "logs", data / "browser-profile"):
        path.mkdir(parents=True, exist_ok=True)
    return AppDirs(config=config, data=data, logs=data / "logs", profile=data / "browser-profile")


@pytest.fixture
def uni(tmp_path: Path) -> Path:
    root = tmp_path / "uni"
    for child in ("classes/IA/moodle", "_INBOX/_MOODLE", ".hermes"):
        (root / child).mkdir(parents=True, exist_ok=True)
    return root


@pytest.fixture
def fake_runner():
    """Stands in for `pull.cmd_sync`. Records its kwargs and can block or fail on demand."""
    calls: list[dict] = []

    def runner(**kwargs):
        calls.append(kwargs)
        return 0

    runner.calls = calls
    return runner


@pytest.fixture
def browser_found(monkeypatch):
    """A browser that exists, without needing one to exist: the check is the engine's."""
    monkeypatch.setattr(api_mod.pull, "found_browser",
                        lambda preferred="auto", explicit=None: ("brave", "/usr/bin/brave"))
    monkeypatch.setattr(api_mod.pull, "browser_candidates",
                        lambda preferred="auto", explicit=None: ["/usr/bin/brave"])


@pytest.fixture
def api(dirs, uni, cfg, fake_runner, browser_found):
    instance = Api(dirs=dirs, cfg=cfg, uni_root=uni, runner=fake_runner)
    instance._session = {"state": "ok", "expires": None}
    return instance


class TestSurface:
    def test_the_public_methods_are_exactly_the_documented_ones(self):
        public = {name for name in dir(Api)
                  if not name.startswith("_") and callable(getattr(Api, name))}
        assert public == set(Api.METHODS), sorted(public ^ set(Api.METHODS))

    def test_no_generic_escape_hatch_exists(self):
        for forbidden in ("run", "exec", "eval", "read_file", "write_file", "shell", "system",
                          "open_path", "open_url", "navigate", "getenv", "read_text"):
            assert not hasattr(Api, forbidden), f"{forbidden} is a bridge method"

    def test_no_method_returns_a_credential_shaped_string(self, api):
        payload = json.dumps(api.get_state())
        for marker in ("sesskey", "MoodleSession", "Authorization", "Bearer ", "password",
                       "cookie"):
            assert marker.lower() not in payload.lower(), f"{marker} appears in get_state"

    # pywebview calls every payload-taking method with ONE positional argument; the no-argument
    # methods are called with none. This table is what the harness below follows.
    TAKES_PAYLOAD = {"save_settings", "pick_folder", "list_courses", "preview", "sync", "poll",
                     "open_folder", "report", "window_action"}
    NO_PAYLOAD = {"get_state", "sign_out", "file_now", "cancel", "login", "check_updates", "quit"}

    def test_the_payload_table_matches_the_surface(self):
        assert self.TAKES_PAYLOAD | self.NO_PAYLOAD == set(Api.METHODS)

    def test_every_method_answers_with_ok_or_a_coded_error(self, api):
        """No method may raise into pywebview: an exception there is a JS promise rejection."""
        for name in Api.METHODS:
            if name in ("login", "quit", "check_updates"):
                continue
            method = getattr(api, name)
            result = method({}) if name in self.TAKES_PAYLOAD else method()
            assert isinstance(result, dict), name
            assert "ok" in result, name
            if not result["ok"]:
                assert result["error"]["code"].startswith("E_"), name


class TestWhatPythonExposesToJavaScript:
    """The measured surface, not the intended one.

    pywebview builds `window.pywebview.api` with `util.generate_js_object`, which walks
    `dir(js_api)` and RECURSES into every public non-callable attribute that has a `__module__` -
    which is every `Path` and every config dict. Before the fix that made these private, this
    exact walk found 378 entries, including `dirs.config.read_text`, `.write_text`, `.unlink`,
    `.mkdir` and `.glob`: a filesystem API in the page, and the `open_folder` allow-list would
    have been decorative.

    These tests re-implement pywebview's walker (from webview/util.py, 6.2.1) so the assertion is
    about the LIBRARY's behaviour, not about our own idea of it.
    """

    @staticmethod
    def _exposed(instance) -> set[str]:
        import inspect

        def get_args(func):
            return list(inspect.getfullargspec(func).args)

        def walk(obj, base_name="", functions=None, seen=None, depth=0):
            if functions is None:
                functions = {}
            if seen is None:
                seen = []
            if id(obj) in seen or depth > 6:
                return functions
            seen.append(id(obj))
            for name in dir(obj):
                try:
                    full_name = f"{base_name}.{name}" if base_name else name
                    if name.startswith("_"):
                        continue                      # what pywebview skips
                    attr = getattr(obj, name)
                    if not getattr(attr, "_serializable", True):
                        continue                      # what pywebview honours
                    if inspect.ismethod(attr) or inspect.isfunction(attr):
                        functions[full_name] = get_args(attr)[1:]
                    elif inspect.isclass(attr) or (
                            isinstance(attr, object) and not callable(attr)
                            and hasattr(attr, "__module__")):
                        walk(attr, full_name, functions, seen, depth + 1)
                except Exception:
                    continue
            return functions

        return set(walk(instance))

    def test_only_the_documented_bridge_methods_are_reachable(self, api):
        exposed = self._exposed(api)
        assert exposed == set(Api.METHODS), sorted(exposed ^ set(Api.METHODS))

    def test_no_dotted_path_leaks_through_a_public_attribute(self, api):
        dotted = {name for name in self._exposed(api) if "." in name}
        assert not dotted, sorted(dotted)[:20]

    def test_the_filesystem_verbs_that_were_leaking_are_gone(self, api):
        exposed = self._exposed(api)
        for verb in ("read_text", "write_text", "unlink", "mkdir", "glob", "rglob", "rename",
                     "open", "iterdir", "chmod", "symlink_to", "read_bytes", "resolve"):
            assert verb not in exposed, verb

    def test_the_dunder_surface_is_not_walked(self, api):
        exposed = self._exposed(api)
        assert not {n for n in exposed if n.startswith("__")}

    def test_an_arbitrary_python_object_does_not_appear(self, api):
        exposed = self._exposed(api)
        assert "Path" not in exposed and "PosixPath" not in exposed


class TestOpenFolder:
    def test_an_enum_value_opens_the_inbox(self, api, uni, monkeypatch):
        opened: list[str] = []
        monkeypatch.setattr(api, "_open_path", lambda path: opened.append(str(path)))
        result = api.open_folder({"which": "inbox"})
        assert result["ok"] is True, result
        assert opened == [str((uni / "_INBOX").resolve())]

    def test_an_arbitrary_path_is_refused_as_bad_args(self, api):
        result = api.open_folder({"which": "C:\\Windows\\System32"})
        assert result["ok"] is False
        assert result["error"]["code"] == api_mod.E_BAD_ARGS

    def test_a_path_shaped_value_is_refused(self, api):
        for value in ("../../..", "/etc", "inbox/../../..", "inbox\x00", None, 7, ["inbox"]):
            result = api.open_folder({"which": value})
            assert result["ok"] is False
            assert result["error"]["code"] == api_mod.E_BAD_ARGS, value

    def test_a_missing_payload_is_refused(self, api):
        assert api.open_folder(None)["error"]["code"] == api_mod.E_BAD_ARGS

    def test_resolution_refuses_a_symlink_that_steps_outside(self, api, uni, tmp_path, monkeypatch):
        """The last check before a shell call: the RESOLVED path must stay under a root."""
        outside = tmp_path / "somewhere-else"
        outside.mkdir()
        link = uni / "_INBOX" / "escape"
        try:
            link.symlink_to(outside, target_is_directory=True)
        except (OSError, NotImplementedError):
            pytest.skip("this filesystem cannot create a symlink")
        assert api._resolve_inside_roots(link) is None

    def test_the_logs_folder_is_allowed_even_though_it_is_not_under_uni(self, api, dirs):
        assert api._resolve_inside_roots(dirs.logs) == dirs.logs.resolve()

    def test_a_configured_root_is_allowed(self, api, uni):
        assert api._resolve_inside_roots(uni / "classes") == (uni / "classes").resolve()


class TestWindowAction:
    def test_minimize_and_toggle_maximize_work_and_validate(self, api):
        assert api.window_action({"action": "minimize"})["ok"] is True
        res = api.window_action({"action": "toggle_maximize"})
        assert res["ok"] is True and res["maximized"] is True
        res2 = api.window_action({"action": "toggle_maximize"})
        assert res2["ok"] is True and res2["maximized"] is False

    def test_invalid_window_action_or_edge_is_refused(self, api):
        for bad in (None, "minimize", {}, {"action": "close"}, {"action": "resize_start", "edge": "top"}):
            res = api.window_action(bad)
            assert res["ok"] is False
            assert res["error"]["code"] == api_mod.E_BAD_ARGS, bad

    def test_on_progress_populates_poll(self, api):
        api._on_progress("IA", 3, 10)
        res = api.poll({"cursor": 0})
        assert res["ok"] is True
        assert res["progress"] == [{"course": "IA", "done": 3, "total": 10, "finished": False}]


class TestArguments:
    def test_course_ids_must_be_strings(self, api):
        for bad in ([1, 2], [{"name": "IA"}], "IA", [None], [""], ["x" * 300]):
            result = api.sync({"course_ids": bad})
            assert result["ok"] is False
            assert result["error"]["code"] == api_mod.E_BAD_ARGS, bad

    def test_an_unknown_course_is_refused(self, api, uni):
        (uni / ".hermes" / "moodle-courses.json").write_text(
            json.dumps([{"name": "Algorithms", "url": "u", "class_short": "ALG"}]),
            encoding="utf-8")
        result = api.preview({"course_ids": ["UC inventada"]})
        assert result["ok"] is False
        assert result["error"]["code"] == api_mod.E_BAD_ARGS

    def test_an_over_long_course_list_is_refused(self, api):
        result = api.sync({"course_ids": [f"c{i}" for i in range(api_mod.MAX_COURSE_IDS + 1)]})
        assert result["error"]["code"] == api_mod.E_BAD_ARGS

    def test_poll_cursor_must_be_a_non_negative_int(self, api):
        for bad in ([-1], ["3"], [True], [None]):
            result = api.poll({"cursor": bad[0]})
            assert result["error"]["code"] == api_mod.E_BAD_ARGS, bad

    def test_settings_reject_unknown_enums_and_out_of_range_numbers(self, api):
        assert api.save_settings({"browser": {"preferred": "netscape"}})["ok"] is False
        assert api.save_settings({"sync": {"delay_s": 30}})["ok"] is False
        assert api.save_settings({"sync": {"delay_s": -0.5}})["ok"] is False
        assert api.save_settings({"year": "26"})["ok"] is False
        assert api.save_settings({"moodle": {"base_url": "http://moodle.example.edu"}})["ok"] is False

    def test_settings_reject_a_non_absolute_profile_root(self, api):
        result = api.save_settings({"profiles": [{"name": "x", "uni_root": "uni", "default": True}]})
        assert result["ok"] is False
        assert result["error"]["code"] == api_mod.E_BAD_ARGS

    def test_settings_without_a_default_profile_are_refused(self, api):
        result = api.save_settings({"profiles": [{"name": "x", "uni_root": "/tmp/x",
                                                  "default": False}]})
        assert result["ok"] is False

    def test_a_valid_settings_write_lands_on_disk(self, api, dirs):
        result = api.save_settings({"sync": {"delay_s": 1.5, "auto_file": True}})
        assert result["ok"] is True, result
        saved = json.loads((dirs.config / "config.json").read_text(encoding="utf-8"))
        assert saved["sync"]["delay_s"] == 1.5
        assert saved["sync"]["auto_file"] is True

    def test_report_only_accepts_html(self, api):
        assert api.report({"format": "pdf"})["error"]["code"] == api_mod.E_BAD_ARGS


class TestRuns:
    def test_a_sync_hands_the_selected_courses_to_the_engine(self, api, fake_runner):
        result = api.sync({"course_ids": ["IA"], "auto_file": False})
        assert result["ok"] is True, result
        _wait(api)
        assert fake_runner.calls, "the runner was never called"
        assert fake_runner.calls[0]["only"] == ["IA"]
        assert fake_runner.calls[0]["dry"] is False

    def test_a_second_run_is_refused_while_one_is_live(self, api, fake_runner):
        import threading
        gate = threading.Event()

        def blocking(**kwargs):
            fake_runner.calls.append(kwargs)
            gate.wait(3)
            return 0

        api._runner = blocking
        assert api.sync({"course_ids": []})["ok"] is True
        try:
            second = api.sync({"course_ids": []})
            assert second["ok"] is False
            assert second["error"]["code"] == api_mod.E_BUSY
        finally:
            gate.set()
            _wait(api)

    def test_cancel_reaches_the_engine(self, api, fake_runner, monkeypatch):
        import threading
        gate = threading.Event()
        calls: list[str] = []

        def blocking(**kwargs):
            gate.wait(3)
            return 0

        api._runner = blocking
        monkeypatch.setattr(api_mod.pull, "request_cancel", lambda: calls.append("cancel"))
        api.sync({"course_ids": []})
        result = api.cancel()
        assert result == {"ok": True, "cancelled": True}
        assert calls == ["cancel"]
        gate.set()
        _wait(api)

    def test_no_browser_is_a_designed_state_not_a_crash(self, api, monkeypatch):
        monkeypatch.setattr(api_mod.pull, "found_browser",
                            lambda preferred="auto", explicit=None: ("", ""))
        result = api.sync({"course_ids": []})
        assert result["ok"] is False
        assert result["error"]["code"] == api_mod.E_NO_BROWSER

    def test_a_dead_session_blocks_the_run(self, api):
        api._set_session("signed_out", None)
        result = api.sync({"course_ids": []})
        assert result["error"]["code"] == api_mod.E_SESSION

    def test_no_root_is_a_designed_state(self, dirs, cfg, fake_runner, browser_found):
        instance = Api(dirs=dirs, cfg=cfg, uni_root=None, runner=fake_runner)
        instance._session = {"state": "ok", "expires": None}
        result = instance.preview({"course_ids": []})
        assert result["error"]["code"] == api_mod.E_NO_ROOT

    def test_a_clean_run_ends_done_and_records_it(self, api, fake_runner):
        api.sync({"course_ids": []})
        _wait(api)
        state = api.get_state()
        assert state["run"]["phase"] in (api_mod.PHASE_DONE, api_mod.PHASE_ERROR)
        assert state["last_run"]["phase"] in (api_mod.PHASE_DONE, api_mod.PHASE_ERROR)


class TestNoSecondFullCrawl:
    """A preview already resolved the files; the sync must not walk every course to find them again.

    The measured cost of the old behaviour was two full crawls for one new deck: the preview read
    every course and module, then the sync read them all again to discover the same list.
    """

    def _preview_with(self, api, rows, counts):
        """Stand in for a finished preview: the manifest on disk plus the collected target list."""
        manifest = {"at": "2026-11-28T10:00", "dry_run": True, "base": "https://x/2627",
                    "courses": rows, "totals": {}}
        api._uni_root.joinpath(".hermes").mkdir(parents=True, exist_ok=True)
        api._uni_root.joinpath(".hermes", "moodle-sync.json").write_text(
            json.dumps(manifest), encoding="utf-8")
        api._collect_preview(["IA"])

    def test_one_new_item_is_the_only_target_the_sync_hands_the_engine(self, api, fake_runner):
        self._preview_with(api, [{
            "name": "IA", "url": "https://x/course/view.php?id=1",
            "files": [
                {"section": "T1", "url": "https://x/pluginfile.php/1/new.pdf",
                 "name": "new.pdf", "action": "would-download"},
                {"section": "T1", "url": "https://x/pluginfile.php/1/old.pdf",
                 "name": "old.pdf", "action": "unchanged"},
            ]}], None)

        result = api.sync({"course_ids": ["IA"]})
        assert result["ok"] is True, result
        assert result["mode"] == "targeted", result
        assert result["targets"] == 1, result
        _wait(api)

        assert len(fake_runner.calls) == 1, fake_runner.calls
        sent = fake_runner.calls[0]["target_urls"]
        assert list(sent) == ["https://x/pluginfile.php/1/new.pdf"], sent
        assert sent["https://x/pluginfile.php/1/new.pdf"]["course"] == "IA"
        # The unchanged file is not in the list, so it cannot be fetched or re-checked.
        assert "https://x/pluginfile.php/1/old.pdf" not in sent

    def test_zero_new_items_finishes_without_starting_a_run(self, api, fake_runner):
        self._preview_with(api, [{
            "name": "IA", "url": "https://x/course/view.php?id=1",
            "files": [{"section": "T1", "url": "https://x/pluginfile.php/1/old.pdf",
                       "name": "old.pdf", "action": "unchanged"}]}], None)

        result = api.sync({"course_ids": ["IA"]})
        assert result["ok"] is True, result
        assert result["mode"] == "cached", result
        assert result["targets"] == 0, result
        assert fake_runner.calls == [], f"the engine was launched for zero new items: {fake_runner.calls}"
        state = api.get_state()
        assert state["run"]["phase"] == api_mod.PHASE_DONE
        assert state["run"]["running"] is False

    def test_a_sync_works_in_one_pass_with_no_preview_at_all(self, api, fake_runner):
        """Step 3's Sincronizar must not require a preview first."""
        result = api.sync({"course_ids": ["IA"]})
        assert result["ok"] is True, result
        assert result["mode"] == "full", result
        assert result["preview_reason"] == "no preview"
        _wait(api)
        assert len(fake_runner.calls) == 1
        assert fake_runner.calls[0]["target_urls"] is None
        assert fake_runner.calls[0]["dry"] is False

    def test_a_preview_for_another_selection_is_not_reused(self, api, fake_runner):
        """A stale target list would download the wrong UCs: the run must fall back to a crawl."""
        self._preview_with(api, [{
            "name": "IA", "url": "https://x/course/view.php?id=1",
            "files": [{"section": "T1", "url": "https://x/pluginfile.php/1/new.pdf",
                       "name": "new.pdf", "action": "would-download"}]}], None)

        result = api.sync({"course_ids": ["Databases"]})
        assert result["ok"] is True, result
        assert result["mode"] == "full", result
        assert result["preview_reason"] == "selection changed"
        _wait(api)
        assert fake_runner.calls[0]["target_urls"] is None

    def test_the_targets_are_spent_after_a_successful_targeted_sync(self, api, fake_runner):
        """Two syncs in a row must not replay the same preview for ever."""
        self._preview_with(api, [{
            "name": "IA", "url": "https://x/course/view.php?id=1",
            "files": [{"section": "T1", "url": "https://x/pluginfile.php/1/new.pdf",
                       "name": "new.pdf", "action": "would-download"}]}], None)
        api.sync({"course_ids": ["IA"]})
        _wait(api)
        second = api.sync({"course_ids": ["IA"]})
        assert second["mode"] == "full", second
        _wait(api)

    def test_preview_survives_a_manifest_that_is_not_there(self, api, fake_runner):
        """A preview that wrote nothing must not claim a target list it never collected."""
        api._collect_preview(["IA"])
        result = api.sync({"course_ids": ["IA"]})
        assert result["mode"] == "full", result
        _wait(api)


class TestDirectSyncLeavesNoEmptyCard:
    """Pressing `Sincronizar` with no preview must fill Pronto and step 3, not just the inbox.

    The bug this pins (28/11/2026): the files arrived, and the page said `0 novos · 0 revistos ·
    0 já tinhas` over an empty table, because only `preview()` ever read the manifest back. The
    numbers were written to `moodle-sync.json` and never picked up.
    """

    # What `pull.cmd_sync` leaves on disk for one real run: two files landed in one course, one
    # was a teacher's revision, two were already held, and one resource yielded nothing.
    MANIFEST = {
        "at": "2026-11-28T10:00", "dry_run": False, "base": "https://moodle.example.edu/2627",
        "courses": [
            {"name": "Algorithms", "url": "https://moodle.example.edu/course/view.php?id=1",
             "files": [
                 {"section": "T1", "url": "https://x/pluginfile.php/1/lab1.pdf",
                  "name": "lab1.pdf", "action": "downloaded", "bytes": 2048},
                 {"section": "T2", "url": "https://x/pluginfile.php/1/deck.pdf",
                  "name": "deck.pdf", "action": "revised", "bytes": 4096},
                 {"section": "T1", "url": "https://x/pluginfile.php/1/old.pdf",
                  "name": "old.pdf", "action": "unchanged", "bytes": 1024},
                 {"section": "T1", "url": "https://x/pluginfile.php/1/dup.pdf",
                  "name": "dup.pdf", "action": "duplicate", "bytes": 512},
             ],
             "blind": [{"section": "T9", "url": "https://x/mod/resource/view.php?id=99"}]},
            {"name": "Operating Systems", "url": "https://moodle.example.edu/course/view.php?id=2",
             "files": [
                 {"section": "P1", "url": "https://x/pluginfile.php/2/sheet.pdf",
                  "name": "sheet.pdf", "action": "downloaded", "bytes": 8192},
                 {"section": "P1", "url": "https://x/pluginfile.php/2/done.pdf",
                  "name": "done.pdf", "action": "already-saved", "bytes": 256},
                 {"section": "P1", "url": "https://x/pluginfile.php/2/exam.exe",
                  "name": "exam.exe", "action": "skipped", "bytes": 0},
             ]},
        ],
        "totals": {"found": 7, "downloaded": 2, "revised": 1, "already_saved": 1,
                   "duplicates": 1, "errors": 0, "blind": 1},
    }

    def _direct_sync(self, api) -> None:
        """A sync whose runner leaves the manifest a real run leaves. No preview, ever."""

        def runner(**kwargs):
            assert kwargs["dry"] is False, "this test is about a REAL run"
            api._uni_root.joinpath(".hermes").mkdir(parents=True, exist_ok=True)
            api._uni_root.joinpath(".hermes", "moodle-sync.json").write_text(
                json.dumps(self.MANIFEST), encoding="utf-8")
            return 0

        api._runner = runner
        result = api.sync({"course_ids": ["Algorithms", "Operating Systems"]})
        assert result["ok"] is True, result
        assert result["mode"] == "full", result            # no preview to reuse
        _wait(api)

    def test_the_pronto_card_gets_real_totals(self, api):
        self._direct_sync(api)
        state = api.get_state()
        assert state["run"]["phase"] == api_mod.PHASE_DONE, state["run"]
        assert state["last_run"]["totals"] == {"new": 2, "revised": 1, "unchanged": 3}

    def test_totals_survive_a_reconnect_with_only_get_state(self, api):
        """A reopened window reads `last_run` from disk state, not from a poll it never made."""
        self._direct_sync(api)
        assert api.get_state()["last_run"]["totals"]["new"] == 2
        assert api.get_state()["last_run"]["totals"]["unchanged"] == 3

    def test_step_3_lists_what_the_sync_actually_did(self, api):
        self._direct_sync(api)
        preview = api.get_state()["preview"]
        names = {row["name"] for row in preview["rows"]}
        # The three files that changed, and the blind resource - nothing that was already held.
        assert "lab1.pdf" in names and "deck.pdf" in names and "sheet.pdf" in names
        assert "https://x/mod/resource/view.php?id=99" in names
        assert "old.pdf" not in names and "dup.pdf" not in names and "exam.exe" not in names
        kinds = {row["name"]: row["kind"] for row in preview["rows"]}
        assert kinds["lab1.pdf"] == "new" and kinds["deck.pdf"] == "revised"
        assert kinds["https://x/mod/resource/view.php?id=99"] == "blind"
        sizes = {row["name"]: row["size"] for row in preview["rows"]}
        assert sizes["lab1.pdf"] == 2048 and sizes["sheet.pdf"] == 8192

    def test_the_run_reports_what_it_did_instead_of_zeroing_itself(self, api):
        """The strip must tell the truth after a real run, and the button must not promise work.

        These were conflated into one wrong assertion (28/11/2026): zeroing `new`/`revised` stopped
        "Sincronizar 3 itens" but made the strip claim every file was already held ("igual 3" over
        a table of 2 written files). The button is disambiguated by the run PHASE, not by doctoring
        the counts, so the counts stay honest and the label still reads "Sincronizar outra vez".
        """
        self._direct_sync(api)
        counts = api.get_state()["preview"]["counts"]
        assert counts["new"] == 2 and counts["revised"] == 1
        assert counts["unchanged"] == 3              # a real 3, not new+revised+unchanged folded in
        assert counts["blind"] == 1 and counts["skipped"] == 1
        # `total` is what a preview uses to say "Sincronizar N itens"; the done branch ignores it.
        assert counts["total"] == 3

    def test_the_same_numbers_come_out_of_a_manifest_with_no_totals_block(self, api):
        """An interrupted or hand-written manifest has per-course counters only; use them."""
        manifest = json.loads(json.dumps(self.MANIFEST))
        manifest.pop("totals")
        api._uni_root.joinpath(".hermes").mkdir(parents=True, exist_ok=True)
        api._uni_root.joinpath(".hermes", "moodle-sync.json").write_text(
            json.dumps(manifest), encoding="utf-8")
        assert api._collect_sync() == {"new": 2, "revised": 1, "unchanged": 3}

    def test_a_cancelled_run_does_not_publish_totals(self, api):
        """Only codes 0 and 1 have a finished manifest. A cancel must not claim numbers."""
        api._runner = lambda **kwargs: 3           # the engine's cancel code
        api.sync({"course_ids": ["Algorithms"]})
        _wait(api)
        state = api.get_state()
        assert "totals" not in (state["last_run"] or {}), state["last_run"]

    def test_a_preview_and_a_sync_read_the_same_manifest_the_same_way(self, api):
        """The two paths share one parser; this is the contract that keeps them from drifting.

        The bug was never in the parser, it was that the sync path did not call it at all - so the
        rows on screen depended on which button was pressed. Reading the same file twice must
        produce the same rows for the files that changed. The ONE deliberate difference: a preview
        also lists `skipped` rows (a URL rule the user may want to see before committing), while a
        finished run lists only what it did.
        """
        api._uni_root.joinpath(".hermes").mkdir(parents=True, exist_ok=True)
        api._uni_root.joinpath(".hermes", "moodle-sync.json").write_text(
            json.dumps(self.MANIFEST), encoding="utf-8")

        api._collect_preview(["Algorithms", "Operating Systems"])
        from_preview = api.get_state()["preview"]
        totals = api._collect_sync()
        from_sync = api.get_state()["preview"]

        changed = ("new", "revised", "blind")
        assert [r for r in from_preview["rows"] if r["kind"] in changed] == from_sync["rows"]
        assert any(r["kind"] == "skipped" for r in from_preview["rows"])
        assert not any(r["kind"] == "skipped" for r in from_sync["rows"])
        assert totals == {"new": 2, "revised": 1, "unchanged": 3}


class TestReport:
    def test_every_moodle_string_is_escaped(self, api, uni):
        (uni / ".hermes" / "moodle-sync.json").write_text(json.dumps({
            "at": "2026-11-27T10:00", "base": "https://moodle.example.edu",
            "courses": [{"name": "<script>alert(1)</script>",
                         "files": [{"section": "<img onerror=x>", "name": "a&b.pdf",
                                    "action": "downloaded", "bytes": 1024}]}],
        }), encoding="utf-8")
        result = api.report({"format": "html"})
        assert result["ok"] is True, result
        written = Path(result["path"]).read_text(encoding="utf-8")
        assert "<script>alert(1)</script>" not in written
        assert "&lt;script&gt;" in written
        assert "<img onerror" not in written

    def test_the_report_lands_inside_the_inbox(self, api, uni):
        (uni / ".hermes" / "moodle-sync.json").write_text(
            json.dumps({"courses": [], "at": "x", "base": "y"}), encoding="utf-8")
        result = api.report({"format": "html"})
        assert result["ok"] is True
        assert Path(result["path"]).resolve().is_relative_to((uni / "_INBOX").resolve())


class TestLog:
    def test_poll_returns_only_what_is_new(self, api):
        api._append_log("one")
        api._append_log("two")
        first = api.poll({"cursor": 0})
        assert first["log"]["lines"] == ["one", "two"]
        cursor = first["log"]["cursor"]
        api._append_log("three")
        second = api.poll({"cursor": cursor})
        assert second["log"]["lines"] == ["three"]

    def test_the_log_is_bounded(self, api):
        for i in range(api_mod.MAX_LOG_LINES + 50):
            api._append_log(str(i))
        assert len(api._log_lines) <= api_mod.MAX_LOG_LINES


def _wait(api, timeout: float = 5.0) -> None:
    """Wait for the worker thread to finish, without sleeping a fixed time."""
    import time
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if not api._run.get("running"):
            return
        time.sleep(0.01)
    raise AssertionError("the run did not finish")


class _FakePage:
    """A page that records what was done to it: navigations, waits, closes."""

    def __init__(self, url="https://elearning.example.invalid/my/"):
        self.url = url
        self.gotos = 0
        self.waits = 0
        self._closed = False
        self.logout_links = 1

    def is_closed(self):
        return self._closed

    def close(self):
        self._closed = True

    def wait_for_timeout(self, ms):
        self.waits += 1

    def locator(self, selector):
        """Enough of the Playwright locator for `is_logged_in`."""
        page = self

        class _Loc:
            def count(self):
                if "username" in selector:
                    return 0
                if "logout" in selector or "course/view.php" in selector:
                    return page.logout_links
                return 0

        return _Loc()


class _FakeContext:
    def __init__(self, page):
        self.pages = [page]
        self.closed = False

    def new_page(self):
        return self.pages[0]

    def close(self):
        self.closed = True


class _FakePlaywright:
    """Stands in for `sync_playwright()`: a context manager with one page."""

    def __init__(self, page):
        self.page = page
        self.context = None

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def __call__(self):
        return self


class TestLoginLoop:
    """The login window must never navigate twice.

    `_login_worker` used to call `pull.goto` inside its polling loop, once every 1.5 s. On the real
    IdP that reloaded the sign-in form while the user was typing on it, so the login could not
    be completed at all. These tests pin the two behaviours the fix introduced: one navigation, and
    a window the user closed ending the wait at once instead of after five minutes.
    """

    @pytest.fixture
    def login_env(self, api, monkeypatch, tmp_path):
        """A fake browser, a fake IdP, and a `pull` that records navigations."""
        page = _FakePage()
        ctx = _FakeContext(page)
        fake = _FakePlaywright(page)

        monkeypatch.setattr(api_mod.pull, "open_context", lambda p, headless: ctx)
        monkeypatch.setattr(api_mod.pull, "find_base", lambda page, year=None: "https://elearning.example.invalid/2627")
        monkeypatch.setattr(api_mod.pull, "IDP_HOSTS", ("idp.example.invalid",))

        navigations: list[str] = []

        def fake_goto(page_, url, tries=2):
            navigations.append(url)
            page_.url = url
            page_.gotos += 1
            return type("Resp", (), {"status": 200})()

        monkeypatch.setattr(api_mod.pull, "goto", fake_goto)
        # The signed-in check is the engine's; here it answers from the page we hand it, so the
        # test is about the LOOP, not about Boost's markup.
        return {"page": page, "ctx": ctx, "playwright": fake, "navigations": navigations,
                "api": api}

    def test_goto_is_called_exactly_once_however_long_the_wait(self, login_env, monkeypatch):
        """The critical regression: the loop must not re-navigate, ever.

        The loop is driven by a clock that only advances when the worker WAITS, so the test
        exercises real polling iterations without spending five minutes doing it.
        """
        page = login_env["page"]
        api = login_env["api"]
        monkeypatch.setattr(api_mod, "_session_page_ok", lambda p, resp=None: False)

        clock = {"now": 0.0}

        def fake_monotonic():
            return clock["now"]

        real_wait = page.wait_for_timeout

        def wait_that_ticks(ms):
            real_wait(ms)
            clock["now"] += ms / 1000.0          # each poll advances the deadline clock

        page.wait_for_timeout = wait_that_ticks
        monkeypatch.setattr(api_mod.time, "monotonic", fake_monotonic)
        monkeypatch.setattr(api_mod, "LOGIN_TIMEOUT_S", 6.0)

        code = api._login_worker(login_env["playwright"])

        assert code == 2, code
        assert page.waits >= 2, f"the loop did not iterate: {page.waits} waits"
        assert len(login_env["navigations"]) == 1, login_env["navigations"]
        assert login_env["navigations"] == ["https://elearning.example.invalid/2627/my/"]
        assert page.gotos == 1, f"{page.gotos} navigations: the loop reloaded the login page"
        assert api._session_view()["state"] == "signed_out"

    def test_an_already_signed_in_profile_returns_at_once(self, login_env, monkeypatch):
        api = login_env["api"]
        monkeypatch.setattr(api_mod, "_session_page_ok", lambda p, resp=None: True)

        code = api._login_worker(login_env["playwright"])

        assert code == 0
        assert len(login_env["navigations"]) == 1
        assert login_env["page"].waits == 0, "a live session must not wait at all"
        assert api._session_view()["state"] == "ok"

    def test_closing_the_window_exits_cleanly_with_code_2(self, login_env, monkeypatch):
        """A window the user closed is not a hang: it is an answer, and it arrives at once."""
        page = login_env["page"]
        api = login_env["api"]
        monkeypatch.setattr(api_mod, "_session_page_ok", lambda p, resp=None: False)
        real_wait = page.wait_for_timeout

        def wait_and_close(ms):
            real_wait(ms)
            page.close()          # the user closes the login window mid-poll

        page.wait_for_timeout = wait_and_close

        code = api._login_worker(login_env["playwright"])

        assert code == 2, code
        assert page.waits == 1, f"the loop kept polling a closed page ({page.waits} waits)"
        assert api._session_view()["state"] == "signed_out"
        assert any("janela de login fechada" in line for line in api._log_lines), api._log_lines

    def test_the_context_is_always_closed(self, login_env, monkeypatch):
        monkeypatch.setattr(api_mod, "_session_page_ok", lambda p, resp=None: True)
        login_env["api"]._login_worker(login_env["playwright"])
        assert login_env["ctx"].closed is True

    def test_a_cancel_in_the_loop_raises_cancelled(self, login_env, monkeypatch):
        api = login_env["api"]
        monkeypatch.setattr(api_mod, "_session_page_ok", lambda p, resp=None: False)
        monkeypatch.setattr(api_mod.pull, "cancel_requested", lambda: True)

        with pytest.raises(api_mod.pull.Cancelled):
            api._login_worker(login_env["playwright"])

    def test_an_unreachable_moodle_is_code_3_not_a_traceback(self, login_env, monkeypatch):
        api = login_env["api"]

        def unreachable(page_, url, tries=2):
            raise api_mod.pull.Unreachable("cannot resolve the host")

        monkeypatch.setattr(api_mod.pull, "goto", unreachable)
        code = api._login_worker(login_env["playwright"])
        assert code == 3
        assert login_env["ctx"].closed is True


class TestSessionPageCheck:
    """The rules that stop the IdP's own form ever counting as a session."""

    @pytest.fixture(autouse=True)
    def fake_hosts(self, monkeypatch):
        """`host_allowed` derives its allow-list from MOODLE, so point it at the test host."""
        monkeypatch.setattr(api_mod.pull, "MOODLE", "https://elearning.example.invalid")
        monkeypatch.setattr(api_mod.pull, "IDP_HOSTS", ("idp.example.invalid",))

    def test_the_idp_form_is_not_a_session(self):
        page = _FakePage(url="https://idp.example.invalid/idp/profile/SAML2/Redirect/SSO")
        assert api_mod._session_page_ok(page) is False

    def test_moodles_login_page_is_not_a_session(self):
        page = _FakePage(url="https://elearning.example.invalid/login/index.php")
        assert api_mod._session_page_ok(page) is False

    def test_a_foreign_host_is_not_a_session(self):
        page = _FakePage(url="https://elsewhere.invalid/my/")
        assert api_mod._session_page_ok(page) is False

    def test_a_dashboard_with_a_logout_link_is_a_session(self):
        page = _FakePage(url="https://elearning.example.invalid/2627/my/")
        assert api_mod._session_page_ok(page) is True

    def test_a_closed_page_is_not_a_session(self):
        page = _FakePage(url="https://elearning.example.invalid/2627/my/")
        page.close()
        assert api_mod._session_page_ok(page) is False


class TestBrowserChoice:
    def test_the_reported_browser_carries_a_display_name(self, api):
        info = api.get_state()["browser"]
        assert info["label"] == "Brave", info
        assert info["name"] == "brave", "the enum must stay lowercase for settings"


class TestNoConsole:
    """The `sys.stdin is None` crash, and the two exit-2 paths that used to be one.

    A packaged `--windowed` Windows .exe has no console. `input()` there raises
    `RuntimeError: lost sys.stdin`, which reached the page as "Não deu · RuntimeError: lost
    sys.stdin" - a Python class name in a user-facing banner (28/11/2026).
    """

    def test_the_bridge_never_lets_the_engine_prompt(self, api, fake_runner):
        """Every run is started with non_interactive=True, so no call site can forget it."""
        api.preview({"course_ids": []})
        _wait(api)
        api.sync({"course_ids": []})
        _wait(api)
        assert len(fake_runner.calls) == 2, fake_runner.calls
        assert all(c.get("non_interactive") is True for c in fake_runner.calls), fake_runner.calls

    def test_the_engine_reports_no_session_as_a_code_not_a_traceback(self, dirs, uni, cfg,
                                                                   browser_found):
        instance = Api(dirs=dirs, cfg=cfg, uni_root=uni, runner=lambda **kw: 2)
        try:
            instance.sync({"course_ids": []})
            _wait(instance)
            run = instance.get_state()["run"]
            assert run["phase"] == api_mod.PHASE_ERROR
            assert run["error"] == api_mod.ENGINE_NO_SESSION, run
            assert instance._session_view()["state"] == "signed_out"
        finally:
            api_mod.pull.reset_cancel()

    def test_no_courses_is_not_reported_as_an_expired_session(self, dirs, uni, cfg, browser_found):
        def runner(**kwargs):
            return 2

        instance = Api(dirs=dirs, cfg=cfg, uni_root=uni, runner=runner)
        try:
            instance._append_log("  ! no UC at all in that year folder - wrong academic year")
            instance.sync({"course_ids": []})
            _wait(instance)
            assert instance.get_state()["run"]["error"] == api_mod.ENGINE_NO_COURSES
        finally:
            api_mod.pull.reset_cancel()

    def test_a_failure_message_never_carries_a_python_class_name(self, dirs, uni, cfg,
                                                                browser_found):
        """`{type(exc).__name__}: {exc}` stays in the log drawer, never in the bridge's error."""
        def boom(**kwargs):
            raise RuntimeError("lost sys.stdin")

        instance = Api(dirs=dirs, cfg=cfg, uni_root=uni, runner=boom)
        try:
            instance.sync({"course_ids": []})
            _wait(instance)
            state = instance.get_state()
            assert "RuntimeError" not in json.dumps(state["run"]), state["run"]
            assert any("RuntimeError" in line for line in instance._log_lines), \
                "the technical detail must still reach the log drawer"
        finally:
            api_mod.pull.reset_cancel()


class TestSessionCookiesInRam:
    """The session survives Entrar -> Pré-visualizar, and never touches the disk.

    `MoodleSession` is a SESSION cookie: Chromium keeps it in memory, so closing the login window
    destroyed it and the next run started signed out. The fix holds the cookies on the Api instance
    - not in the config, not in a log line, not in `get_state`.
    """

    COOKIES = [{"name": "MoodleSession", "value": "abc123", "domain": "elearning.example.invalid",
                "path": "/", "httpOnly": True},
               {"name": "idp_sso", "value": "def456", "domain": "idp.example.invalid", "path": "/"}]

    def test_get_state_carries_no_cookie_value(self, api):
        with api._lock:
            api._session_cookies = [dict(c) for c in self.COOKIES]
        payload = json.dumps(api.get_state())
        assert "abc123" not in payload and "def456" not in payload
        assert "MoodleSession" not in payload
        assert "cookies" not in json.dumps(list(api.get_state())), "no cookies key at all"

    def test_poll_does_not_leak_them_either(self, api):
        with api._lock:
            api._session_cookies = [dict(c) for c in self.COOKIES]
        assert "abc123" not in json.dumps(api.poll({"cursor": 0}))

    def test_report_does_not_leak_them(self, api, uni):
        (uni / ".hermes" / "moodle-sync.json").write_text(json.dumps({"courses": []}),
                                                          encoding="utf-8")
        with api._lock:
            api._session_cookies = [dict(c) for c in self.COOKIES]
        result = api.report({"format": "html"})
        assert result["ok"] is True
        assert "abc123" not in Path(result["path"]).read_text(encoding="utf-8")

    def test_sign_out_clears_them(self, api):
        with api._lock:
            api._session_cookies = [dict(c) for c in self.COOKIES]
        result = api.sign_out()
        assert result["ok"] is True, result
        assert api._session_cookies == []
        assert api._session_view()["state"] == "signed_out"

    def test_quit_clears_them(self, api):
        with api._lock:
            api._session_cookies = [dict(c) for c in self.COOKIES]
        api.quit()
        assert api._session_cookies == []

    def test_a_run_hands_the_cookies_back_to_the_engine(self, dirs, uni, cfg, browser_found):
        """The real seam: `_run_engine` is what injects them, and it is not bypassable."""
        seen: dict = {}

        class _FakePullRunner:
            def __call__(self, **kwargs):
                seen.update(kwargs)
                return 0

        instance = Api(dirs=dirs, cfg=cfg, uni_root=uni, runner=_FakePullRunner())
        with instance._lock:
            instance._session_cookies = [dict(c) for c in self.COOKIES]
        instance.sync({"course_ids": []})
        _wait(instance)
        assert seen.get("non_interactive") is True
        assert [c["name"] for c in seen.get("cookies") or []] == ["MoodleSession", "idp_sso"]

    def test_the_login_worker_keeps_the_session_before_closing(self, api, monkeypatch):
        """Capture happens while the context is still alive: after close the jar is empty."""
        page = _FakePage(url="https://elearning.example.invalid/2627/my/")

        class _CtxWithCookies(_FakeContext):
            def __init__(self, page):
                super().__init__(page)
                self.jar = [{"name": "MoodleSession", "value": "from-login",
                             "domain": "elearning.example.invalid", "path": "/"}]
                self.closed_at = None

            def cookies(self):
                if self.closed:
                    raise AssertionError("the cookies were read after the context closed")
                return self.jar

        ctx = _CtxWithCookies(page)
        monkeypatch.setattr(api_mod.pull, "open_context", lambda p, headless: ctx)
        monkeypatch.setattr(api_mod.pull, "find_base",
                            lambda page, year=None: "https://elearning.example.invalid/2627")
        monkeypatch.setattr(api_mod.pull, "IDP_HOSTS", ("idp.example.invalid",))
        monkeypatch.setattr(api_mod.pull, "MOODLE", "https://elearning.example.invalid")
        monkeypatch.setattr(api_mod.pull, "goto",
                            lambda page_, url, tries=2: type("R", (), {"status": 200})())
        monkeypatch.setattr(api_mod, "_session_page_ok", lambda p, resp=None: True)

        assert api._login_worker(_FakePlaywright(page)) == 0
        assert [c["name"] for c in api._session_cookies] == ["MoodleSession"]
        assert ctx.closed is True

    def test_nothing_is_written_to_disk(self, api, dirs):
        """A cookie in `config.json` would be a credential on disk. There is no such write."""
        with api._lock:
            api._session_cookies = [dict(c) for c in self.COOKIES]
        assert api.save_settings({"sync": {"delay_s": 0.4}})["ok"] is True
        for path in dirs.config.rglob("*"):
            if path.is_file():
                blob = path.read_bytes()
                assert b"abc123" not in blob, path
                assert b"def456" not in blob, path
                assert b"MoodleSession" not in blob, path


class TestIsLoggedInRejectsAGuestPage:
    """The session-drop root cause: a guest page also has course links."""

    class _GuestPage:
        """Moodle's guest front page: a sign-in link AND course cards."""

        def __init__(self, url="https://elearning.example.invalid/2627/my/"):
            self.url = url

        def is_closed(self):
            return False

        def locator(self, selector):
            counts = {
                'input[name="username"], input#username, #id_username': 0,
                'a[href*="logout"]': 0,
                '[data-region="usermenu"] .usermenu': 0,
                ".usermenu": 0,
                'a[href*="/user/profile.php"]': 0,
                'a[href*="/login/index.php"], a[href*="/login/"]': 1,      # "Entrar"
                'a[href*="/course/view.php"]': 7,                          # course cards
            }
            page = self

            class _Loc:
                def count(self):
                    return counts.get(selector, 0)

            return _Loc()

    def test_a_guest_dashboard_is_not_a_session(self, monkeypatch):
        monkeypatch.setattr(api_mod.pull, "MOODLE", "https://elearning.example.invalid")
        page = self._GuestPage()
        assert api_mod.pull.is_logged_in(page) is False
        assert api_mod._session_page_ok(page) is False

    def test_course_links_alone_are_never_enough(self, monkeypatch):
        monkeypatch.setattr(api_mod.pull, "MOODLE", "https://elearning.example.invalid")
        page = self._GuestPage(url="https://elearning.example.invalid/course/index.php")
        assert api_mod.pull.is_logged_in(page) is False

    def test_the_signed_in_dashboard_still_passes(self, monkeypatch):
        """The fix must not be "reject everything": a logout link is still a session."""
        monkeypatch.setattr(api_mod.pull, "MOODLE", "https://elearning.example.invalid")
        page = _FakePage(url="https://elearning.example.invalid/2627/my/")
        assert api_mod.pull.is_logged_in(page) is True
        assert api_mod._session_page_ok(page) is True


class TestWindowActionToggleAndDrag:
    """pywebview's `window.maximized` is a static init flag and never flips after `maximize()`."""

    def test_toggle_maximize_restores_even_when_window_maximized_attr_is_static_false(self, api):
        calls = []

        class _StaticMaxWindow:
            maximized = False   # mirrors real webview.Window.__init__

            def maximize(self):
                calls.append("maximize")

            def restore(self):
                calls.append("restore")

        api._window = _StaticMaxWindow()
        r1 = api.window_action({"action": "toggle_maximize"})
        r2 = api.window_action({"action": "toggle_maximize"})
        assert r1["ok"] is True and r1["maximized"] is True
        assert r2["ok"] is True and r2["maximized"] is False
        assert calls == ["maximize", "restore"]

    def test_drag_start_is_allowed_action(self, api):
        res = api.window_action({"action": "drag_start"})
        assert res["ok"] is True and res["action"] == "drag_start"
