"""The window's static surface: the CSP, the absence of inline code, and the string set.

Why this file is a test and not a review note: every one of these rules is the kind of thing that
is true on the day it is written and quietly false three commits later. Under a strict
`script-src 'self'` an inline handler does not degrade - it stops working - so a regression here
is a dead button, and the only cheap way to catch it is to read the files.

Nothing here launches a browser. The rendered states are checked by the `browser_exec` pass in
the Phase 2B report; this covers what can be proven from the source.
"""
from __future__ import annotations

import json
import re
from pathlib import Path

import pytest

UI = Path(__file__).resolve().parents[1] / "src" / "moodle_hermes" / "app" / "ui"


@pytest.fixture(scope="module")
def html() -> str:
    return (UI / "index.html").read_text(encoding="utf-8")


@pytest.fixture(scope="module")
def js() -> str:
    return (UI / "app.js").read_text(encoding="utf-8")


@pytest.fixture(scope="module")
def css() -> str:
    return (UI / "app.css").read_text(encoding="utf-8")


@pytest.fixture(scope="module")
def strings() -> str:
    return (UI / "strings.js").read_text(encoding="utf-8")


class TestPolicy:
    def test_the_meta_tag_is_the_documented_policy(self, html):
        match = re.search(
            r'<meta http-equiv="Content-Security-Policy"\s+content="([^"]+)"', html)
        assert match, "no CSP meta tag"
        policy = match.group(1)
        for directive in ("default-src 'self'", "script-src 'self'", "style-src 'self'",
                          "img-src 'self' data:", "connect-src 'none'"):
            assert directive in policy, directive
        assert "unsafe-inline" not in policy
        assert "unsafe-eval" not in policy
        assert "http:" not in policy and "https:" not in policy
        assert "*" not in policy.replace("'self'", "")

    def test_there_is_no_inline_script(self, html):
        assert not re.search(r"<script(?![^>]*\bsrc=)[^>]*>", html), "a script without src"
        tags = re.findall(r"<script\b[^>]*>", html)
        assert len(tags) == 2, tags
        for tag in tags:
            # A file:// document has an opaque origin, so a module fetch fails CORS inside
            # WebView2 and the page renders blank. Classic scripts are the only option.
            assert "module" not in tag, tag
            assert "defer" not in tag and "async" not in tag, f"order matters: {tag}"

    def test_there_is_no_inline_style_or_style_attribute(self, html):
        assert not re.search(r"<style[\s>]", html), "a <style> block"
        assert not re.search(r'\sstyle\s*=\s*"', html), "a style attribute"

    def test_there_is_no_event_handler_attribute(self, html):
        assert not re.search(r'\son[a-z]+\s*=\s*"', html), "an on* handler"

    def test_no_remote_resource_is_referenced(self, html, css, js):
        for name, body in (("index.html", html), ("app.css", css), ("app.js", js)):
            for match in re.findall(r"https?://[^\s\"')]+", body):
                # The SVG namespace is a string, not a fetch: it never resolves to a request.
                assert match.startswith("http://www.w3.org/"), (name, match)


class TestNoMarkupFromData:
    def test_innerHTML_never_appears_outside_a_comment(self, js):
        for number, line in enumerate(js.splitlines(), start=1):
            stripped = line.strip()
            if stripped.startswith("*") or stripped.startswith("/*") or stripped.startswith("//"):
                continue
            assert "innerHTML" not in line, f"app.js:{number}: {stripped}"
            assert "outerHTML" not in line, f"app.js:{number}: {stripped}"
            assert "insertAdjacentHTML" not in line, f"app.js:{number}: {stripped}"
            assert "document.write" not in line, f"app.js:{number}: {stripped}"

    def test_the_only_markup_the_script_builds_is_via_createElement(self, js):
        assert "createElement" in js
        assert "createTextNode" in js or "textContent" in js

    def test_eval_and_friends_are_absent(self, js, strings):
        for body in (js, strings):
            assert not re.search(r"\beval\s*\(", body)
            assert "new Function" not in body
            assert "setTimeout(\"" not in body and "setInterval(\"" not in body

    def test_the_page_makes_no_network_request(self, js):
        for forbidden in ("fetch(", "XMLHttpRequest", "WebSocket", "navigator.sendBeacon",
                          "import("):
            assert forbidden not in js, forbidden


class TestStrings:
    def test_every_data_str_key_resolves(self, html, strings):
        keys = set(re.findall(r'data-str(?:-title)?="([^"]+)"', html))
        assert keys, "no data-str attributes at all"
        body = _strings_object(strings)
        missing = sorted(key for key in keys if _lookup(body, key) is None)
        assert not missing, f"unresolved: {missing}"

    def test_every_id_the_script_wires_exists_in_the_markup(self, html, js):
        """A `$("x").addEventListener` on an id that index.html does not have is a dead button at
        load time - the listener throws and everything after it in wire() never runs."""
        wired = set(re.findall(r'\$\("([a-z0-9-]+)"\)\.addEventListener', js))
        present = set(re.findall(r'id="([a-z0-9-]+)"', html))
        assert wired, "no wired ids found"
        missing = sorted(wired - present)
        assert not missing, f"app.js wires ids that are not in index.html: {missing}"

    def test_no_brazilian_portuguese_crept_in(self, strings):
        # The header comment names the PT-BR words on purpose ("ficheiro, not arquivo"), so the
        # check runs on the code only - otherwise the rule's own explanation fails the rule.
        code = _strip_comments(strings).lower()
        for word in ("arquivo", "carregando", "tela", "senha", "usuário", "voce", "você",
                     "cadastro", "celular", "gerenciar", "planejamento"):
            assert word not in code, f"PT-BR: {word}"

    def test_no_emoji_in_the_string_set(self, strings):
        for char in strings:
            assert not (0x1F300 <= ord(char) <= 0x1FAFF), f"emoji: {char!r}"
            assert not (0x2600 <= ord(char) <= 0x27BF), f"symbol: {char!r}"

    def test_the_three_steps_are_named(self, strings):
        body = _strings_object(strings)
        for key in ("steps.one", "steps.two", "steps.three"):
            assert isinstance(_lookup(body, key), str), key

    def test_every_designed_state_has_a_heading_and_a_body(self, strings):
        body = _strings_object(strings)
        states = body["states"]
        for name in ("first_run", "no_browser", "uni_missing", "session_expired", "offline",
                     "layout_changed", "config_bad"):
            assert "heading" in states[name], name
            assert "body" in states[name], name

    def test_both_send_and_cancel_copy_exists(self, strings):
        body = _strings_object(strings)
        assert _lookup(body, "preview.fileAction")
        assert _lookup(body, "preview.fileActionOne")
        assert _lookup(body, "syncing.cancel")
        assert _lookup(body, "preview.autoFile")


class TestIcons:
    def test_every_icon_the_script_names_exists_on_disk(self, js):
        listed = re.search(r"const ICONS = \[(.*?)\];", js, re.S)
        assert listed, "no ICONS list"
        names = re.findall(r'"([a-z-]+)"', listed.group(1))
        assert len(names) >= 20
        for name in names:
            assert (UI / "icons" / f"{name}.svg").is_file(), name

    def test_every_data_icon_in_the_markup_is_in_the_list(self, html, js):
        listed = re.search(r"const ICONS = \[(.*?)\];", js, re.S).group(1)
        available = set(re.findall(r'"([a-z-]+)"', listed))
        used = set(re.findall(r'data-icon="([a-z-]+)"', html))
        assert used <= available, sorted(used - available)

    def test_the_icon_set_has_a_licence_file(self):
        licence = (UI / "icons" / "LICENSE.md").read_text(encoding="utf-8")
        assert "Public domain" in licence or "CC0" in licence

    def test_every_line_icon_is_a_24_grid_current_colour_svg(self):
        """The 24 UI icons. logo.svg is excluded: it is the brand mark on a 256 grid, copied
        from assets/brand/logo.svg and used as a CSS mask, so it has no colour of its own."""
        paths = sorted((UI / "icons").glob("*.svg"))
        assert len(paths) == 27, [p.name for p in paths]
        for path in paths:
            if path.name == "logo.svg":
                continue
            body = path.read_text(encoding="utf-8")
            assert 'viewBox="0 0 24 24"' in body, path.name
            assert "currentColor" in body, path.name
            assert 'aria-hidden="true"' in body, path.name
            assert "fill=\"none\"" in body, path.name

    def test_the_bundled_logo_is_byte_identical_to_the_master(self):
        master = UI.parents[3] / "assets" / "brand" / "logo.svg"
        assert (UI / "icons" / "logo.svg").read_bytes() == master.read_bytes(), \
            "ui/icons/logo.svg drifted from assets/brand/logo.svg"


class TestContrast:
    """The numbers in app.css, recomputed. A palette tweak that breaks AA fails here."""

    @staticmethod
    def _lum(hex_colour: str) -> float:
        h = hex_colour.lstrip("#")
        channels = [int(h[i:i + 2], 16) / 255 for i in (0, 2, 4)]
        linear = [c / 12.92 if c <= 0.04045 else ((c + 0.055) / 1.055) ** 2.4 for c in channels]
        return 0.2126 * linear[0] + 0.7152 * linear[1] + 0.0722 * linear[2]

    @classmethod
    def ratio(cls, fg: str, bg: str) -> float:
        a, b = cls._lum(fg), cls._lum(bg)
        high, low = max(a, b), min(a, b)
        return (high + 0.05) / (low + 0.05)

    @pytest.mark.parametrize("fg,bg,need", [
        ("#1B1B1B", "#FFFFFF", 4.5),   # light ink on surface
        ("#4A4A4A", "#FFFFFF", 4.5),   # light ink-2
        ("#6B6B6B", "#FFFFFF", 4.5),   # light ink-3
        ("#6B6B6B", "#F3F3F3", 4.5),   # light ink-3 on the window
        ("#007A48", "#FFFFFF", 4.5),   # light accent as text
        ("#FFFFFF", "#007A48", 4.5),   # text on the accent button
        ("#005536", "#E8F3ED", 4.5),   # selected chip
        ("#0F6B3E", "#E6F2EB", 4.5),   # ok badge
        ("#8A5A00", "#FBF0D9", 4.5),   # warn badge
        ("#A32219", "#FCEBE9", 4.5),   # danger badge
        ("#0058B0", "#FFFFFF", 3.0),   # light focus ring
        ("#F2F2F2", "#232323", 4.5),   # dark ink
        ("#C2C2C2", "#232323", 4.5),   # dark ink-2
        ("#9A9A9A", "#232323", 4.5),   # dark ink-3
        ("#9A9A9A", "#1B1B1B", 4.5),   # dark ink-3 on the window
        ("#3FB27F", "#232323", 4.5),   # dark accent as text
        ("#0C1F16", "#3FB27F", 4.5),   # text on the dark accent button
        ("#8ED9B4", "#1D3329", 4.5),   # dark selected chip
        ("#5FCB92", "#17301F", 4.5),   # dark ok badge
        ("#E0B25C", "#322818", 4.5),   # dark warn badge
        ("#FF9C93", "#3A1D1B", 4.5),   # dark danger badge
        ("#6FB6FF", "#232323", 3.0),   # dark focus ring
    ])
    def test_pairs_clear_their_threshold(self, fg, bg, need):
        assert self.ratio(fg, bg) >= need, f"{fg} on {bg} = {self.ratio(fg, bg):.2f}"

    def test_the_brand_mark_clears_three_to_one_on_both_hosts(self):
        """Non-text contrast: the mark is a logo, so 3:1 is the bar, and #007A48 meets it."""
        assert self.ratio("#007A48", "#F3F3F3") >= 3.0
        assert self.ratio("#007A48", "#202020") >= 3.0

    def test_the_design_tokens_are_declared_in_one_place(self, css):
        light = css.split("@media (prefers-color-scheme: dark)")[0]
        for token in ("--bg:", "--surface:", "--ink:", "--accent:", "--focus:", "--danger:"):
            assert token in light, token
        # Two declarations of the accent, and no more: one light, one dark. The dark block is
        # written twice (OS route + manual override), so a third would mean a stray palette.
        declared = re.findall(r"^\s*--accent:\s*#[0-9A-Fa-f]{6};", css, re.M)
        assert len(declared) == 3, declared


class TestReducedMotion:
    def test_motion_is_disabled_when_asked(self, css):
        match = re.search(r"@media\s*\(prefers-reduced-motion:\s*reduce\)\s*\{(.*?)\n\}",
                          css, re.S)
        assert match, "no reduced-motion block"
        block = match.group(1)
        assert "animation-duration: 1ms !important" in block
        assert "transition-duration: 1ms !important" in block

    def test_forced_colours_are_handled(self, css):
        assert "forced-colors: active" in css


class TestLayoutRegressions:
    """The layout bugs the first real Windows smoke test found, pinned as rules of the sheet.

    Each assertion is about a property whose absence produced a VISIBLE defect, so a later tidy-up
    that "simplifies" the rule fails here instead of shipping the same defect again.
    """

    def test_the_app_places_every_region_in_a_named_row(self, css):
        """With auto-flow the drawer slid up into the `1fr` row and stretched to 270 px."""
        for region in ("\\.topbar", "\\.body", "\\.drawer", "\\.footer"):
            assert re.search(r"\.app > " + region + r"\s*\{\s*grid-row:\s*[1-4];", css), region

    def test_no_duplicate_brand_title_and_custom_window_controls_exist(self, html, js):
        assert 'class="brand__name"' not in html
        for wid in ("win-min", "win-max", "win-close"):
            assert f'id="{wid}"' in html
            assert f'$("{wid}")' in js

    def test_the_closed_drawer_track_cannot_grow(self, css):
        """`0fr` has an automatic MINIMUM: the log's own 9rem kept the closed row 144 px tall."""
        bare = _strip_comments(css)
        block = _block(bare, r"\.drawer")
        assert "minmax(0, 0fr)" in block, block
        # and the OPEN state needs a size the parent can honour: `.app` gives the drawer an `auto`
        # row, so `1fr` there resolved to nothing and the drawer never expanded.
        opened = re.search(r'\.drawer\[data-open="true"\]\s*\{(.*?)\n\}', bare, re.S)
        assert opened, "no open-drawer rule"
        assert "1fr" not in opened.group(1), "1fr in an auto row is a fraction of nothing"
        # a concrete height, not `auto`: `auto` is what failed to expand in the first place
        height = re.search(r"height:\s*([^;]+);", opened.group(1))
        assert height, opened.group(1)
        assert height.group(1).strip() != "auto", opened.group(1)
        assert "rem" in height.group(1) or "px" in height.group(1), height.group(1)

    def test_the_path_box_is_left_aligned_and_clips_with_an_ellipsis(self, css):
        """`direction: rtl` on a FLEX box overflowed the text 221 px to the left of its own
        container, which is what read as a right-aligned path across a wide dark box."""
        bare = _strip_comments(css)          # the rule's own explanation names what it forbids
        block = _block(bare, r"\.path")
        assert "direction: ltr" in block, block
        assert "text-align: left" in block, block
        assert "text-overflow: ellipsis" in block, block
        assert "overflow: hidden" in block, block
        assert "white-space: nowrap" in block, block
        assert "display: flex" not in block, "a flex .path is what broke the ellipsis"
        assert "rtl" not in block, block

    def test_a_centred_card_can_still_scroll_when_it_is_taller_than_the_window(self, css):
        block = _block(_strip_comments(css), r"\.centred")
        # plain `center` clips the top of an overflowing card with no way to scroll to it;
        # `safe center` keeps the centring when it fits and starts at the top when it does not.
        assert "align-content: center;" in block, block
        assert "align-content: safe center;" in block, block
        assert "overflow: auto" in block, block


class TestStatesAreNeverDeadEnds:
    def test_session_expired_offers_a_way_back(self, html, js):
        """The card used to be a trap: the stepper is hidden on a non-step view, so the only exits
        were the settings panel and closing the app."""
        assert re.search(r'id="se-back"', html), "no Voltar button on the session-expired card"
        assert re.search(r'\$\("se-back"\)\.addEventListener', js), "se-back is not wired"
        match = re.search(r'\$\("se-back"\)\.addEventListener\("click",\s*\(\)\s*=>\s*\{\s*'
                          r'setView\("([a-z0-9-]+)"\)', js)
        assert match, "se-back does not navigate"
        assert match.group(1) == "step-1", match.group(1)

    def test_a_dead_end_state_clears_the_footer_status(self, js):
        """A stale "A comparar com o que já tens…" under "A sessão terminou" says a run is live."""
        match = re.search(r"const STATUSLESS_VIEWS = \[(.*?)\];", js, re.S)
        assert match, "no STATUSLESS_VIEWS list"
        listed = set(re.findall(r'"([a-z0-9-]+)"', match.group(1)))
        for view in ("session-expired", "offline", "no-browser", "uni-missing", "layout-changed"):
            assert view in listed, view
        assert 'setStatus("", "")' in js

    def test_moving_between_steps_drops_a_stale_failure(self, js):
        block = re.search(r"function setStep\(n\)\s*\{(.*?)\n\}", js, re.S)
        assert block, "no setStep()"
        assert "clearStaleStatus()" in block.group(1), block.group(1)


class TestBrowserLabel:
    def test_the_browser_row_offers_a_shortcut_to_the_browser_settings(self, html, js):
        for button_id in ("d-browser-change", "fr-browser-change"):
            assert re.search(rf'id="{button_id}"', html), button_id
            assert re.search(rf'\$\("{button_id}"\)\.addEventListener', js), button_id
        assert 'openSettings("browser")' in js, "the Alterar button does not open the Browser tab"

    def test_the_found_browser_is_named_with_a_capital_letter(self, js):
        """`edge encontrado` mid-sentence was a real defect on the smoke test."""
        assert "function browserName(" in js
        # both the welcome card and step 1 must go through it, never straight to state.browser.name
        assert js.count("browserName(state.browser)") >= 2
        assert "{ name: state.browser.name }" not in js


class TestThemeToggle:
    """Light/dark, in the topbar, with three invariants that are each a real bug if broken.

    1. The two dark palettes must be identical - the OS route and the manual override are two
       copies of one palette, and a one-sided edit is invisible until someone overrides.
    2. A LIGHT override must beat a dark OS, so the media query is scoped `:not([data-theme="light"])`.
    3. The stored value is the CHOICE, never the rendered theme, or "follow Windows" is lost the
       first time the OS flips.
    """

    def test_the_override_and_the_media_route_carry_the_same_palette(self, css):
        os_route = re.search(
            r"@media\s*\(prefers-color-scheme:\s*dark\)\s*\{\s*:root:not\(\[data-theme=\"light\"\]\)"
            r"\s*\{(.*?)\n\s*\}\s*\n\}", css, re.S)
        assert os_route, "no OS-scoped dark block"
        manual = re.search(r':root\[data-theme="dark"\]\s*\{(.*?)\n\}', css, re.S)
        assert manual, "no :root[data-theme=\"dark\"] block"
        # Compare TOKENS, not layout: the media-query copy is nested one level deeper.
        def tokens(block: str) -> dict:
            pairs = {}
            for line in block.splitlines():
                found = re.match(r"\s*(--[a-z0-9-]+:\s*[^;]+;|color-scheme:\s*[^;]+;)", line)
                if found:
                    name, _, value = found.group(1).partition(":")
                    pairs[name.strip()] = value.strip()
            return pairs

        assert tokens(os_route.group(1)) == tokens(manual.group(1)), (
            "the two dark palettes have drifted; one of them is stale")
        assert tokens(manual.group(1)), "the manual dark block declares no tokens"

    def test_an_os_dark_does_not_beat_an_explicit_light(self, css):
        assert ':root:not([data-theme="light"])' in css
        # and the bare `:root` rule must not be inside the media query any more
        block = css.split("@media (prefers-color-scheme: dark)", 1)[1]
        assert not re.search(r"\n\s*:root\s*\{", block), "an unscoped :root in the dark media query"

    def test_native_controls_follow_the_chosen_theme(self, css):
        assert re.search(r':root\[data-theme="light"\]\s*\{\s*color-scheme:\s*light;', css)
        assert ':root[data-theme="dark"]' in css
        dark = re.search(r':root\[data-theme="dark"\]\s*\{(.*?)\n\}', css, re.S).group(1)
        assert "color-scheme: dark;" in dark, dark
        root = re.search(r"\n:root\s*\{(.*?)\n\}", css, re.S).group(1)
        assert "color-scheme: light dark;" in root, "the default must still follow the OS"

    def test_the_button_sits_before_definicoes_and_is_a_quiet_square(self, html, css):
        topbar = html.split('<header class="topbar">', 1)[1].split("</header>", 1)[0]
        assert topbar.index('id="btn-theme"') < topbar.index('id="btn-settings"'), \
            "the toggle must be to the LEFT of Definições"
        button = re.search(r"<button[^>]*id=\"btn-theme\".*?</button>", html, re.S).group(0)
        assert 'class="btn btn--quiet btn--icon"' in button, button
        assert 'type="button"' in button, button
        assert 'aria-label=' in button and "title=" in button, button
        assert '<span class="i" id="btn-theme-icon" data-icon="moon" aria-hidden="true">' in button, button
        icon_rule = re.search(r"\.btn--icon\s*\{([^}]*)\}", css).group(1)
        assert "width: var(--control-h)" in icon_rule, icon_rule
        assert "padding: 0" in icon_rule, icon_rule
        # The pair lives in one group so their spacing is a real 4 px gap, not a negative margin
        # borrowed back out of the topbar's own 12 px rhythm.
        assert "margin-right" not in icon_rule, icon_rule
        group = re.search(r"\.topbar__actions\s*\{([^}]*)\}", css)
        assert group, "the two quiet controls need a group to set their inner gap"
        assert "gap: 4px" in group.group(1), group.group(1)
        assert topbar.count('<div class="topbar__actions">') == 1
        # The spacer is also the title bar's drag handle: with `frameless=True` it is the only
        # region left of the window controls that the user can drag the window by.
        assert re.search(r'<div class="topbar__spacer" id="titlebar-drag">'
                         r'</div>', topbar), topbar

    def test_a_renaming_button_does_not_claim_a_pressed_state(self, js):
        """A toggle whose NAME changes must not also set aria-pressed: the two would disagree."""
        body = _strip_comments(js)
        block = body.split("function applyTheme(", 1)[1].split("\nfunction ", 1)[0]
        assert "aria-label" in block, block
        assert "aria-pressed" not in block, (
            "applyTheme() sets both a state-dependent name and aria-pressed; a reader would hear "
            "«Mudar para modo claro, pressed», which contradicts the action")

    def test_both_glyphs_are_registered_everywhere(self, html, css, js):
        for name in ("sun", "moon"):
            assert (UI / "icons" / f"{name}.svg").is_file(), name
            assert f'.i[data-icon="{name}"]' in css, name
        asserted = re.search(r"const ICONS = \[(.*?)\];", js, re.S).group(1)
        names = re.findall(r'"([a-z-]+)"', asserted)
        assert "sun" in names and "moon" in names, names

    def test_the_toggle_names_the_theme_it_switches_to(self, strings):
        body = _strings_object(strings)
        assert body["app"]["themeToLight"] == "Mudar para modo claro"
        assert body["app"]["themeToDark"] == "Mudar para modo escuro"

    def test_the_stored_value_is_the_choice_not_the_resolved_theme(self, js):
        body = _strip_comments(js)
        block = body.split("function saveTheme(", 1)[1].split("\nfunction ", 1)[0]
        assert "THEME_KEY" in block, block
        assert "effectiveTheme()" not in block, "saving the resolved theme pins the override"
        toggle = body.split("function toggleTheme(", 1)[1].split("\nfunction ", 1)[0]
        assert "saveTheme(next)" in toggle, toggle

    def test_the_theme_never_reaches_the_bridge(self, js):
        """`Api.METHODS` is a fixed 13 and stays that way: the theme is UI-only state."""
        assert re.search(r'THEME_KEY\s*=\s*"mh\.theme"', js)
        for block in re.findall(r"function (?:applyTheme|toggleTheme|initTheme|effectiveTheme)\([^)]*\)"
                                r"\s*\{(.*?)\n\}", js, re.S):
            for forbidden in ("call(", "Api.", "postMessage", "save_settings"):
                assert forbidden not in block, forbidden
        assert "localStorage" in js

    def test_the_theme_is_applied_before_the_bridge_is_awaited(self, js):
        """`boot()` waits up to 3 s for pywebview; a theme applied inside it flashes light first."""
        tail = js.rsplit("initTheme();", 1)
        assert len(tail) == 2, "initTheme() is never called"
        after = tail[1]
        assert after.strip().startswith("boot();"), after[:80]
        boot_body = js.split("async function boot()", 1)[1].split("\nfunction ", 1)[0]
        assert "initTheme()" not in boot_body, "initTheme() must not wait for the bridge"

    def test_the_os_change_listener_updates_an_un_overridden_window(self, js):
        block = js.split("function initTheme()", 1)[1].split("\nfunction ", 1)[0]
        assert 'addEventListener("change"' in block, block
        assert "readTheme()" in block, "the listener must not repaint over an explicit choice"


class TestCourseChipsMatch:
    """Step 2: the tick was drawn on every chip, and the count could disagree with the ticks."""

    def test_the_checkmark_selector_targets_the_masked_span(self, css):
        """`icon("check")` builds `<span class="i" data-icon="check">`; `svg` matched nothing."""
        bare = _strip_comments(css)
        assert ".chip__check .i" in bare, "the mask span is not styled"
        assert ".chip[aria-pressed=\"true\"] .chip__check .i" in bare
        assert not re.search(r"\.chip__check\s+svg", bare), "the dead `svg` selector is back"
        hidden = _block(bare, r"\.chip__check \.i")
        assert "opacity: 0" in hidden, hidden
        shown = _block(bare, r'\.chip\[aria-pressed="true"\] \.chip__check \.i')
        assert "opacity: 1" in shown, shown

    def test_course_ids_are_normalised_on_every_write_and_read(self, js):
        bare = _strip_comments(js)
        assert "function courseId(" in bare
        # the Set is only ever fed by courseId(), and every lookup goes through it too
        assert "S.selected.has(courseId(" in bare
        assert "S.selected.add(id)" in bare or "S.selected.add(courseId" in bare
        assert "chip.dataset.courseId = courseId(course)" in bare
        # and the payload is normalised, so the bridge sees strings whatever the DOM held
        assert "[...S.selected].map(courseId)" in bare

    def test_all_and_none_go_through_one_function(self, js):
        bare = _strip_comments(js)
        assert "function setAllSelected(" in bare
        assert 'setAllSelected(true)' in bare and 'setAllSelected(false)' in bare
        # no second place that writes aria-pressed for a whole list
        assert bare.count('chip.setAttribute("aria-pressed"') <= 4, "selection writes have sprawled"


def _strip_comments(js: str) -> str:
    """Remove // and /* */ comments so a check cannot be satisfied or broken by prose."""
    without_block = re.sub(r"/\*.*?\*/", "", js, flags=re.S)
    return re.sub(r"^\s*//.*$", "", without_block, flags=re.M)


def _block(css: str, selector: str) -> str:
    """The body of the FIRST rule matching `selector`. Fails loudly when there is no such rule."""
    match = re.search(r"\n" + selector + r"\s*\{(.*?)\n\}", css, re.S)
    assert match, f"no rule for {selector}"
    return match.group(1)


def _strings_object(strings_js: str) -> dict:
    """Parse the subset of JS the strings file uses, so the keys can be asserted without node."""
    body = strings_js.split("const STR = ", 1)[1]
    body = body.split("\n};", 1)[0] + "\n}"
    body = body.replace('"use strict";', "")
    # Strip line comments that contain no code.
    body = re.sub(r"^\s*//.*$", "", body, flags=re.M)
    body = re.sub(r"/\*.*?\*/", "", body, flags=re.S)
    # Unquoted keys -> quoted.
    body = re.sub(r"([{,]\s*)([A-Za-z_][A-Za-z0-9_]*)(\s*:)", r'\1"\2"\3', body)
    # Trailing commas.
    body = re.sub(r",(\s*[}\]])", r"\1", body)
    return json.loads(body)


def _lookup(body: dict, dotted: str):
    node = body
    for key in dotted.split("."):
        if not isinstance(node, dict) or key not in node:
            return None
        node = node[key]
    return node
