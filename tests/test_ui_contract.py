"""The bridge and the page are two halves of one contract, and nothing used to check it.

The Phase 5 bugs were all of this shape: a `data-str` pointing at a key that no longer existed, an
`input` that was not in `collectSettings()`, `sys.stdin` reached from a windowed build. None of them
could fail a Python test, so all of them shipped (28/11/2026).

These tests read the three UI files as data. They are not a browser and they are not a screenshot;
they are the cheap structural net that catches the silent class.
"""
from __future__ import annotations

import json
import re
import shutil
import subprocess
from pathlib import Path

import pytest

UI = Path(__file__).resolve().parents[1] / "src" / "moodle_hermes" / "app" / "ui"
HTML = (UI / "index.html").read_text(encoding="utf-8")
JS = (UI / "app.js").read_text(encoding="utf-8")
CSS = (UI / "app.css").read_text(encoding="utf-8")
STRINGS_SRC = (UI / "strings.js").read_text(encoding="utf-8")


def _strings() -> dict:
    """The `STR` object literal, as the page sees it.

    A regex cannot tell a nested key from a top-level one, and the whole point here is catching a
    key that moved, so the literal is evaluated for real: node prints the same object `strings.js`
    publishes. Without node, uuids/identifiers are quoted first so the literal becomes valid JSON -
    a compiler of last resort, not a different parser.
    """
    body = STRINGS_SRC.split("const STR =", 1)[1]
    body = body.split("\n};", 1)[0] + "\n}"
    if shutil.which("node"):
        script = body + "\n;process.stdout.write(JSON.stringify(STR));"
        done = subprocess.run(["node", "-e", script], capture_output=True, text=True, timeout=30)
        if done.returncode == 0 and done.stdout:
            return json.loads(done.stdout)
    body = re.sub(r"^\s*//.*$", "", body, flags=re.M)
    body = re.sub(r"([{,]\s*)([A-Za-z_$][\w$]*)(\s*:)", r'\1"\2"\3', body)
    body = re.sub(r",(\s*[}\]])", r"\1", body)
    return json.loads(body)


STR = _strings()


def _leaves(node, prefix=""):
    for key, value in node.items():
        path = f"{prefix}{key}"
        if isinstance(value, dict):
            yield from _leaves(value, path + ".")
        else:
            yield path


LEAVES = set(_leaves(STR))


class TestStringsCoverage:
    def test_the_string_table_parses(self):
        assert "app.title" in LEAVES, "the table must be readable for the rest of these tests"

    def test_every_data_str_in_the_markup_resolves(self):
        """A `data-str` with no key renders as an EMPTY element, silently."""
        used = set(re.findall(r'data-str="([^"]+)"', HTML))
        used -= set(re.findall(r'data-str-title="([^"]+)"', HTML))
        missing = sorted(k for k in used if k not in LEAVES)
        assert missing == [], f"data-str keys with no string: {missing}"

    def test_every_static_str_reference_resolves(self):
        """`STR.a.b` in app.js, including the ones inside a template literal."""
        used = set(re.findall(r"STR\.([A-Za-z_]\w*(?:\.[A-Za-z_]\w*)+)", JS))
        missing = sorted(k for k in used if k not in LEAVES)
        assert missing == [], f"STR.* reads with no string: {missing}"

    def test_the_dynamic_families_are_complete(self):
        """`resolve('session.' + state)` cannot be checked statically, so its families are."""
        for prefix, members in {
            "session.": ("ok", "expiring", "signed_out", "unknown"),
            "session.hint_": ("ok", "expiring", "signed_out", "unknown"),
            "preview.kind.": ("new", "revised", "skipped", "blind", "unchanged"),
            "preview.counts.": ("new", "revised", "unchanged", "skipped", "blind"),
        }.items():
            for member in members:
                assert prefix + member in LEAVES, f"missing {prefix + member}"

    def test_no_copy_says_cego(self):
        """The word read as "blind person". "Só link" says what the row actually is."""
        for path in (UI / "index.html", UI / "app.js", UI / "strings.js"):
            body = path.read_text(encoding="utf-8").lower()
            assert " cego" not in body and '"cego' not in body and ">cego" not in body, path

    def test_the_topbar_no_longer_carries_a_subtitle(self):
        assert 'id="brand-sub"' not in HTML
        assert "app.subtitle" not in STRINGS_SRC

    def test_the_step_one_card_no_longer_explains_the_root(self):
        """`escolhida por perfil` was a debug trace, not a sentence."""
        assert 'id="d-root-why"' not in HTML
        assert "rootWhy" not in STRINGS_SRC
        assert "d-root-why" not in JS


class TestStep3HasOnePrimaryAction:
    """Two buttons both said "Pré-visualizar"; the sync action was the second one."""

    def test_there_is_no_second_primary_button(self):
        assert 'id="btn-sync"' not in HTML, "the duplicate sync button must be gone"

    def test_the_primary_button_switches_label_and_action(self):
        for needle in ('STR.preview.run', 'STR.preview.fileAction', "primary.dataset.action"):
            assert needle in JS, needle

    def test_a_refresh_control_exists_and_is_hidden_at_first(self):
        element = re.search(r'<button[^>]*id="p-refresh"[\s\S]{0,240}?</button>', HTML)
        assert element, "the refresh button must exist"
        block = element.group(0)
        assert "hidden" in block, block
        assert 'data-str="preview.refresh"' in block, block


class TestDefinicoesIsWired:
    """Every control the phase asked for, asserted against the three files at once."""

    def test_profiles_are_collected_so_guardar_persists_them(self):
        """The Profis tab was the one tab Guardar did not save."""
        body = JS.split("function collectSettings()", 1)[1].split("\nfunction ", 1)[0]
        assert "profiles" in body, "collectSettings() must send the profiles"
        assert "profileDraft" in body

    def test_every_profile_control_exists(self):
        for needle in ('"s-profile-add"', "item.default = item === profile", "pick_folder",
                       "remove.disabled"):
            assert needle in JS, needle
        assert 'id="s-profile-add"' in HTML

    def test_routing_supports_add_edit_and_remove(self):
        assert 'id="s-routing-add"' in HTML
        assert "data-routing-code" in JS
        assert "renderRouting()" in JS

    def test_skip_patterns_support_add_and_remove(self):
        assert 'id="s-skip-add"' in HTML
        assert "data-skip" in JS

    def test_the_academic_year_is_configurable(self):
        assert 'id="s-year"' in HTML and 'id="s-year-custom"' in HTML
        assert 'value="auto"' in HTML
        body = JS.split("function collectSettings()", 1)[1].split("\nfunction ", 1)[0]
        assert "year" in body

    def test_the_detected_browser_is_shown_capitalised(self):
        """`Encontrado: brave` was the bug; `browserName()` is the fix."""
        found = re.search(r'fill\(STR\.settings\.browser\.found, \{ name: ([^}]+)\}', JS)
        assert found, "the settings sheet must fill the found-browser line"
        assert "browserName(" in found.group(1), found.group(0)

    def test_saving_reseeds_the_draft_from_the_bridge(self):
        """A field the backend normalised must be shown as stored, not as typed."""
        body = JS.split("async function saveSettings()", 1)[1].split("\nfunction ", 1)[0]
        assert "settingsDraft = JSON.parse" in body
        assert "profileDraft = JSON.parse" in body


class TestErrorsNeverShowPython:
    def test_the_banner_filters_technical_text(self):
        body = JS.split("function humanError(", 1)[1].split("\nfunction ", 1)[0]
        for needle in ("Traceback", "lost sys", "Error:"):
            assert needle in body, needle

    def test_a_known_engine_code_becomes_a_pt_sentence(self):
        for code in ("sem-sessao", "sem-ucs", "offline"):
            assert code in JS, code

    def test_the_footer_does_not_repeat_the_banner(self):
        """`Não deu` appeared twice on one screen."""
        body = JS.split("function handleError(", 1)[1].split("\nfunction ", 1)[0]
        assert 'setStatus("", "")' in body


class TestMarkersCannotHideNewTests:
    """A module-level `pytestmark` deselected the new no-console regressions.

    `tests/test_login.py` carried `pytestmark = pytest.mark.browser`, so every test added to it -
    including the ones that need no browser at all - was skipped by `-m "not browser"`. The tests
    passed by never running (28/11/2026).
    """

    def test_test_login_marks_tests_individually(self):
        src = (Path(__file__).resolve().parent / "test_login.py").read_text(encoding="utf-8")
        assert "pytestmark = pytest.mark.browser" not in src
        assert src.count("@pytest.mark.browser") >= 4

    def test_the_no_console_tests_are_not_browser_marked(self):
        src = (Path(__file__).resolve().parent / "test_login.py").read_text(encoding="utf-8")
        for name in ("test_cmd_sync_with_no_stdin_returns_2_instead_of_raising",
                     "test_cmd_courses_with_no_stdin_returns_2_cleanly",
                     "test_cmd_login_with_no_stdin_is_2_and_closes_the_window"):
            block = src.split(f"def {name}(", 1)
            assert len(block) == 2, name
            previous = block[0].rsplit("\n\n\n", 1)[-1]
            assert "@pytest.mark.browser" not in previous, f"{name} would never run"


class TestUiHygiene:
    def test_no_inline_style_or_script(self):
        """The CSP rules that are about MARKUP; test_ui_csp.py owns the JS-side ones."""
        assert not re.search(r"<script(?![^>]*\bsrc=)", HTML), "no inline script"
        assert "style=" not in HTML, "no inline style attributes"

    def test_every_js_id_lookup_exists_in_the_markup(self):
        """`$("p-refresh")` on a node that was never added is a crash at click time."""
        ids = set(re.findall(r'id="([^"]+)"', HTML))
        used = set(re.findall(r'\$\("([^"]+)"\)', JS))
        assert sorted(used - ids) == []

    def test_the_css_still_defines_the_selectors_the_script_creates(self):
        for selector in (".s-row", ".path--empty", ".btn--quiet"):
            assert selector in CSS, selector


def _rule(selector: str) -> str:
    """One CSS rule's declarations, by exact selector - enough to assert geometry without a browser."""
    pattern = "^" + re.escape(selector) + r"\s*\{(.*?)\}"
    match = re.search(pattern, CSS, re.S | re.M)
    assert match, f"no rule for {selector}"
    return match.group(1)


class TestTheSettingsSheetDoesNotJump:
    """Four tabs, one box. Switching must not resize or re-centre the dialog.

    The sheet was `max-height` + a `1fr` body row, so it shrink-wrapped whichever tab was showing:
    Perfis and Encaminhamento were short, Sincronização was tall, and every tab switch moved the
    window's edges under the cursor (28/11/2026).
    """

    def test_the_sheet_has_a_real_height_not_a_maximum(self):
        body = _rule(".sheet")
        assert "height:" in body, "a max-height shrink-wraps its content; the box needs a height"
        assert "max-height:" not in body, f"max-height is what let it resize per tab:\n{body}"
        assert re.search(r"height:\s*min\(\s*\d+rem\s*,\s*\d+vh\s*\)", body), body

    def test_the_sheet_width_is_capped_against_the_viewport(self):
        body = _rule(".sheet")
        assert re.search(r"width:\s*min\(\s*\d+rem\s*,\s*\d+vw\s*\)", body), body

    def test_the_body_row_can_shrink_so_the_footer_stays_inside(self):
        """`1fr` refuses to shrink below its content and pushes the footer out of the box."""
        body = _rule(".sheet")
        grid = re.search(r"grid-template-rows:\s*([^;]+);", body)
        assert grid, body
        rows = re.findall(r"minmax\([^)]*\)|[^\s]+", grid.group(1))
        assert len(rows) == 4, rows
        assert rows[2].startswith("minmax(0"), f"the body row must be minmax(0, 1fr): {rows}"

    def test_the_body_is_the_part_that_scrolls(self):
        body = _rule(".sheet__body")
        assert "overflow-y: auto" in body, body
        assert "min-height: 0" in body, body

    def test_all_four_tabs_are_in_the_same_body_and_only_one_shows(self):
        panels = re.findall(r'role="tabpanel" id="(panel-[a-z]+)"', HTML)
        assert panels == ["panel-profiles", "panel-moodle", "panel-routing", "panel-browser", "panel-sync"], panels
        body = HTML.split('<div class="sheet__body">', 1)[1].split('<div class="sheet__foot">', 1)[0]
        for panel in panels:
            assert f'id="{panel}"' in body, f"{panel} is outside the scrolling body"
        assert body.count(" hidden") == len(panels) - 1, "exactly one tab may be visible at a time"

    def test_every_tab_is_one_stack_so_the_columns_line_up(self):
        """A tab not built on `.stack` would place its labels at a different inset."""
        for panel in ("panel-profiles", "panel-routing", "panel-browser", "panel-sync"):
            block = HTML.split(f'id="{panel}"', 1)[1].split('role="tabpanel"', 1)[0]
            assert 'class="stack' in block, panel

    def test_every_field_control_in_the_sheet_is_full_width(self):
        """One input narrower than the others is what "not aligned" looked like."""
        assert ".sheet__body .field > .control" in CSS
        assert ".sheet__body .field > .select" in CSS
        body = HTML.split('<div class="sheet__body">', 1)[1].split('<div class="sheet__foot">', 1)[0]
        # A select that is a direct child of a field, with no `grow` helper, relies on the sweep.
        for tag in re.findall(r"<select[^>]*>", body):
            assert "class=" in tag, tag
