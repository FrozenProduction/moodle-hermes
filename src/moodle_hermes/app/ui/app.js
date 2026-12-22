/* Moodle Hermes — the window's behaviour. Plain ES modules, no framework, no bundler.
 *
 * THE THREE RULES
 *   1. NO innerHTML, EVER. Not for a course name, not for a path, not for a log line. Moodle data
 *      reaches the page as a string and is written with `textContent`; the only elements this file
 *      creates are made with `document.createElement` and given text, attributes and a class.
 *      §3E-5. tests/test_ui_csp.py greps for the forbidden names so this cannot drift.
 *   2. NO inline style and no inline event handler: the CSP forbids both. Icon masks are installed
 *      once as CSSOM rules (see `installIcons`), state is carried by `data-` attributes and classes.
 *   3. The bridge is the ONLY channel. Everything is polled through `poll(cursor)` every 400 ms
 *      while a run is live; there is no HTTP fetch anywhere in this file.
 *
 * STATES THIS FILE CAN SHOW, one at a time:
 *   first-run · idle(step 1) · courses(step 2) · preview(step 3) · syncing · done · cancelled ·
 *   error · no-browser · uni-missing · session-expired · offline · layout-changed
 */

/* `STR`, `plural` and `fill` are globals from strings.js, which index.html loads first. A classic
 * script, not an ES module: a `file://` document has an opaque origin, so `type="module"` fails
 * its CORS check inside WebView2 and the page would come up blank. */
/* global STR, plural, fill */

/* ------------------------------------------------------------------ tiny DOM helpers */
const $ = (id) => document.getElementById(id);

/* Set text. The single place a string from anywhere becomes visible content. */
function text(node, value) {
  if (node) node.textContent = value == null ? "" : String(value);
  return node;
}

function show(node, on) {
  if (node) node.hidden = !on;
}

function el(tag, className, value) {
  const node = document.createElement(tag);
  if (className) node.className = className;
  if (value != null) node.textContent = String(value);
  return node;
}

/* One icon element, identical to the static markup: `data-icon` only, never a style attribute. */
function icon(name, className) {
  const span = el("span", className ? `i ${className}` : "i");
  span.setAttribute("data-icon", name);
  span.setAttribute("aria-hidden", "true");
  return span;
}

const ICONS = [
  "folder", "refresh", "check", "x", "alert", "wifi-off", "log-in", "log-out", "sliders",
  "arrow-right", "external", "file-text", "chevron-right", "chevron-down", "info", "inbox",
  "download", "spinner", "clock", "plus", "minus", "trash", "sun", "moon", "maximize", "restore",
];

/* The icon masks live in app.css, one rule per name, generated there from this list. Nothing is
 * installed at run-time: a `style=""` attribute and a CSSOM-inserted rule are both inline styles
 * under `style-src 'self'`, and neither is needed. This function only exists so the boot sequence
 * reads in one place - it asserts the stylesheet actually covered every icon. */
function installIcons() {
  const probe = document.createElement("span");
  probe.className = "i";
  document.body.append(probe);
  const missing = [];
  for (const name of ICONS) {
    probe.setAttribute("data-icon", name);
    const url = getComputedStyle(probe).getPropertyValue("--i").trim();
    if (!url) missing.push(name);
  }
  probe.remove();
  if (missing.length) console.error("icons sem regra CSS:", missing.join(", "));
}

/* ------------------------------------------------------------------ state */
const S = {
  view: "loading",
  step: 1,
  state: null,            // the last get_state payload
  selected: new Set(),
  cursor: 0,
  logLines: [],
  timer: null,
  preview: null,
  rowFilter: "all",
  phase: "",              // the last run phase the page saw: drives the primary button's label
  settingsTab: "profiles",
  settingsDraft: null,
  profileDraft: null,     // the Profis tab's working copy; committed only by Guardar
  dirty: false,
  lastError: "",
};

const POLL_MS = 400;
const FIRST_RUN_KEY = "mh.firstRunDone";
const THEME_KEY = "mh.theme";
const SELECTED_KEY = "mh.selectedCourses";

/* ------------------------------------------------------------------ theme */
/* Light/dark is PURE UI STATE and nothing else: it never crosses the bridge, never touches
 * `Api.METHODS`, and never writes a setting. Three pieces:
 *
 *   effectiveTheme()  what is on screen NOW - the explicit override if there is one, otherwise
 *                     what Windows says.
 *   applyTheme(t)     paints that decision: `data-theme` on <html> (the CSS does the rest), then
 *                     the toggle's own glyph and its name.
 *   initTheme()       reads the saved override and subscribes to the OS, so an un-overridden
 *                     window follows Windows live instead of only at load.
 *
 * The stored value is the USER'S CHOICE, not the current look: storing the resolved theme would
 * turn "follow Windows" into a permanent override the first time the OS flipped.
 */
function readTheme() {
  try {
    const saved = localStorage.getItem(THEME_KEY);
    return saved === "dark" || saved === "light" ? saved : "";
  } catch (err) {
    // A `file://` document in a locked-down host can throw on localStorage. No preference, then.
    return "";
  }
}

function saveTheme(theme) {
  try {
    localStorage.setItem(THEME_KEY, theme);
  } catch (err) {
    // The theme still applies for this session; only the memory of it is lost.
  }
}

function osPrefersDark() {
  return Boolean(window.matchMedia && window.matchMedia("(prefers-color-scheme: dark)").matches);
}

function effectiveTheme() {
  const chosen = document.documentElement.dataset.theme;
  if (chosen === "dark" || chosen === "light") return chosen;
  return osPrefersDark() ? "dark" : "light";
}

function applyTheme(theme) {
  const current = theme === "dark" || theme === "light" ? theme : effectiveTheme();
  document.documentElement.dataset.theme = current;
  const dark = current === "dark";
  const glyph = $("btn-theme-icon");
  if (glyph) glyph.setAttribute("data-icon", dark ? "sun" : "moon");
  const button = $("btn-theme");
  if (button) {
    const label = dark ? STR.app.themeToLight : STR.app.themeToDark;
    button.title = label;
    button.setAttribute("aria-label", label);
    // NO aria-pressed here, on purpose. The name already changes with the state ("Mudar para modo
    // claro" while dark), so a pressed flag would say the state twice and screen readers would
    // announce e.g. «Mudar para modo claro, pressed» - a contradiction, since pressing it makes
    // the window light. The glyph carries the state for sighted users; the name carries it for
    // everyone else.
  }
}

function initTheme() {
  const saved = readTheme();
  applyTheme(saved || effectiveTheme());
  const query = window.matchMedia ? window.matchMedia("(prefers-color-scheme: dark)") : null;
  if (!query) return;
  const follow = () => {
    // Only when the user has not overridden: an explicit choice outranks the OS, always.
    if (!readTheme()) applyTheme(osPrefersDark() ? "dark" : "light");
  };
  if (query.addEventListener) query.addEventListener("change", follow);
  else if (query.addListener) query.addListener(follow);      // older WebView2 hosts
}

function toggleTheme() {
  const next = effectiveTheme() === "dark" ? "light" : "dark";
  saveTheme(next);
  applyTheme(next);
}

/* ------------------------------------------------------------------ strings */
function applyStrings() {
  for (const node of document.querySelectorAll("[data-str]")) {
    text(node, resolve(node.dataset.str));
  }
  for (const node of document.querySelectorAll("[data-str-title]")) {
    node.title = resolve(node.dataset.strTitle);
  }
}

function resolve(path) {
  return path.split(".").reduce((acc, key) => (acc == null ? acc : acc[key]), STR);
}

/* ------------------------------------------------------------------ bridge */
function bridge() {
  return (window.pywebview && window.pywebview.api) || null;
}

async function call(method, payload) {
  const api = bridge();
  if (!api || typeof api[method] !== "function") {
    return { ok: false, error: { code: "E_NO_BRIDGE", message: "" } };
  }
  try {
    const result = payload === undefined ? await api[method]() : await api[method](payload);
    return result || { ok: false, error: { code: "E_EMPTY", message: "" } };
  } catch (err) {
    return { ok: false, error: { code: "E_BRIDGE", message: "", detail: String(err) } };
  }
}

/* ------------------------------------------------------------------ views */
const VIEWS = [
  "view-first-run", "view-no-browser", "view-uni-missing", "view-offline",
  "view-session-expired", "view-layout-changed", "view-step-1", "view-step-2", "view-step-3",
];

function setView(name) {
  const target = `view-${name}`;
  // Defensive: an unknown name used to hide EVERY section and leave a blank window. If the
  // target is not one of the designed views, keep what is on screen and say so in the console.
  if (!VIEWS.includes(target)) {
    console.error("vista desconhecida:", name);
    return;
  }
  S.view = name;
  for (const id of VIEWS) show($(id), id === target);
  // A status line belongs to the action that wrote it. Carrying "A comparar com o que já tens…"
  // onto a dead-end card ("a sessão terminou") told the user something was still running when
  // nothing was - the footer is the only place that text lives, and it lied (smoke test 28/11).
  if (STATUSLESS_VIEWS.includes(name)) setStatus("", "");
  const asStep = { "step-1": 1, "step-2": 2, "step-3": 3 }[name];
  const showSteps = Boolean(asStep);
  show($("steps").parentElement, showSteps);
  if (asStep) setStep(asStep);
  else show($("btn-forward"), false);
  $("main").scrollTop = 0;
}

function syncNavState() {
  const step3 = $("step-3");
  if (step3) step3.disabled = S.step < 3 && !canGo(3);
  const forward = $("btn-forward");
  if (forward && S.step < 3) forward.disabled = !canGo(S.step + 1);
}

/* Views that are not an action: nothing is running, so the footer must not imply that it is. */
const STATUSLESS_VIEWS = ["session-expired", "offline", "no-browser", "uni-missing",
                          "layout-changed", "first-run"];

function setStep(n) {
  S.step = n;
  clearStaleStatus();                 // moving between steps abandons the last attempt's error
  for (const button of document.querySelectorAll(".step")) {
    const value = Number(button.dataset.step);
    button.setAttribute("aria-current", value === n ? "step" : "false");
    button.dataset.done = String(value < n);
    // Back is always allowed; forward only when the current step's precondition is met.
    button.disabled = value > n && !canGo(value);
    button.setAttribute("aria-label", fill(STR.steps.label, {
      n: value, name: resolve(["steps.one", "steps.two", "steps.three"][value - 1]),
    }));
  }
  // The forward action lives in the footer and names the next step. Step 3 carries its own
  // primary button inside the preview card, so the footer one stands down there.
  const forward = $("btn-forward");
  if (forward) {
    show(forward, n < 3);
    text($("btn-forward-label"), n === 1 ? STR.app.proceedToCourses : STR.app.proceedToPreview);
  }
  syncNavState();
}

function setStatus(message, kind) {
  const node = $("status");
  text(node, message || "");
  node.dataset.kind = kind || "";
}

/* A failure message describes ONE attempt. Once the user moves on it is stale, and a stale
 * "Não deu" under a card that is working reads as a second failure (smoke test 28/11). */
function clearStaleStatus() {
  if ($("status").dataset.kind === "error" || $("status").dataset.kind === "warn") setStatus("", "");
}

/* ------------------------------------------------------------------ render: from `get_state` */
function render(state) {
  if (!state || !state.ok) return;
  S.state = state;

  show($("notice-config"), Boolean(state.notice));
  if (state.notice) text($("notice-config-text"), state.notice);

  renderDestination(state);
  renderCourses(state);
  renderRun(state);
  renderLegacy(state);

  if (!state.browser.found) {
    renderNoBrowser(state.browser);
    setView("no-browser");
    return;
  }
  if (state.root && state.root.path && !state.root.exists) {
    text($("um-path"), state.root.path);
    setView("uni-missing");
    return;
  }
  if (!hasChosenFolder(state)) {
    renderFirstRun(state);
    setView("first-run");
    return;
  }
  if (state.run && state.run.phase === "syncing") {
    setView("step-3");
    return;
  }
  if (state.run && state.run.phase === "preview" && state.run.running) {
    setView("step-3");
    return;
  }
  // `S.view` holds the bare name ("step-2"), not the element id ("view-step-2"). Testing for the
  // id here silently sent step 3 back to step 1 on every refresh, because a poll fires right after
  // a preview starts.
  if (/^step-\d$/.test(S.view)) return;                // the user is mid-flow: do not yank it
  setView("step-1");
}

function hasChosenFolder(state) {
  if (state.root && state.root.exists) return true;
  return false;
}

function renderFirstRun(state) {
  const path = state.root && state.root.path;
  const node = $("fr-path");
  text(node, path || STR.destination.noFolder);
  node.classList.toggle("path--empty", !path);
  text($("fr-browser"), state.browser.found
    ? fill(STR.states.first_run.browserFound, { name: browserName(state.browser) })
    : STR.states.first_run.browserNone);
  const year = $("fr-year");
  year.value = (state.settings && state.settings.year) || "auto";
}

/* `state.browser.label` is the server's capitalised name ("Brave"). `name` is the enum, and an
 * older payload may not carry `label` at all - so fall back to capitalising the enum itself, never
 * to printing `edge` mid-sentence. */
function browserName(browser) {
  const source = browser || {};
  if (source.label) return source.label;
  const name = String(source.name || "");
  return name ? name.charAt(0).toUpperCase() + name.slice(1) : "";
}

function renderDestination(state) {
  const profile = state.profile || {};
  text($("d-path"), (state.root && state.root.path) || STR.destination.noFolder);
  $("d-path").classList.toggle("path--empty", !(state.root && state.root.path));

  const select = $("d-profile");
  const wanted = (state.profiles || []).map((p) => p.name).join("\u0000");
  if (select.dataset.options !== wanted) {
    select.replaceChildren();
    for (const item of state.profiles || []) {
      const option = el("option", null, item.name);
      option.value = item.name;
      select.append(option);
    }
    select.dataset.options = wanted;
  }
  select.value = profile.name || "";

  const session = state.session || { state: "unknown" };
  const badge = $("d-badge");
  badge.className = `badge badge--${session.state}`;
  text($("d-badge-text"), resolve(`session.${session.state}`) || STR.session.unknown);
  text($("d-session-hint"), resolve(`session.hint_${session.state}`) || "");
  $("d-signin").disabled = session.state === "ok";
  $("d-signout").disabled = session.state === "signed_out";

  text($("d-browser"), state.browser.found
    ? fill(STR.states.first_run.browserFound, { name: browserName(state.browser) })
    : STR.destination.noBrowserShort);
}

function renderLegacy(state) {
  const legacy = state.legacy_profiles || [];
  show($("d-legacy"), legacy.length > 0);
  if (!legacy.length) return;
  const size = humanBytes(legacy.reduce((sum, item) => sum + (item.bytes || 0), 0));
  text($("d-legacy-text"), fill(STR.destination.legacyBody, { size }));
  text($("d-legacy-path"), legacy.map((item) => item.path).join("\n"));
  $("d-legacy-open").dataset.path = legacy[0].path;
}

function renderNoBrowser(browser) {
  const list = $("nb-tried");
  list.replaceChildren();
  for (const path of browser.tried || []) list.append(el("li", null, path));
  if (!(browser.tried || []).length) list.append(el("li", null, "—"));
}

function renderCourses(state) {
  const courses = state.courses || [];
  const box = $("c-chips");
  show($("c-empty"), courses.length === 0);

  const signature = JSON.stringify(courses.map((c) => [c.id, c.label, c.class, c.new]));
  if (box.dataset.signature !== signature) {
    box.replaceChildren();
    for (const course of courses) {
      const chip = el("button", "chip");
      chip.type = "button";
      chip.setAttribute("aria-pressed", "false");
      chip.setAttribute("aria-label", fill(STR.a11y.selectCourse, { course: course.name }));
      // `dataset` coerces to a string; `S.selected` must hold the SAME string or `has()` misses and
      // the chip never lights up even though the count says it is chosen. The id is normalised in
      // one place (`courseId`) and every read and write goes through it.
      chip.dataset.courseId = courseId(course);
      chip.dataset.class = course.class || "";
      chip.append(el("span", "chip__check"));
      chip.lastChild.append(icon("check"));
      chip.append(el("span", "chip__label", course.label || course.name));
      if (course.new > 0) {
        const badge = el("span", "chip__new", plural(course.new, "{n}", "{n}"));
        badge.setAttribute("aria-label", fill(STR.courses.newBadgeLabel, {
          n: course.new, course: course.name,
        }));
        chip.append(badge);
      }
      if (course.class) chip.title = fill(STR.courses.mapped, { folder: course.class });
      else chip.title = STR.courses.unmapped;
      box.append(chip);
    }
    box.dataset.signature = signature;
  }

  // Selection survives a re-render; restore saved selection once on initial load.
  const known = new Set(courses.map((course) => courseId(course)));
  if (!S.selectionLoaded && courses.length) {
    S.selectionLoaded = true;
    try {
      const saved = JSON.parse(localStorage.getItem(SELECTED_KEY) || "[]");
      if (Array.isArray(saved) && S.selected.size === 0) {
        for (const id of saved) {
          const norm = courseId(id);
          if (known.has(norm)) S.selected.add(norm);
        }
      }
    } catch (err) {}
  }
  for (const id of [...S.selected]) if (!known.has(courseId(id))) S.selected.delete(id);
  for (const chip of box.children) {
    chip.setAttribute("aria-pressed", S.selected.has(courseId(chip.dataset.courseId)) ? "true" : "false");
  }
  renderSelectionCount(courses);
  syncNavState();
}

/* ONE definition of a course id, used everywhere: the chip, the Set, and the payload. A number
 * from the bridge and the same id read back from the DOM ("42") are the same course, and the
 * selected count can no longer disagree with the green checkmarks. */
function courseId(course) {
  const raw = course && typeof course === "object" ? course.id : course;
  return raw == null ? "" : String(raw);
}

function renderSelectionCount(courses) {
  const total = (courses || []).length;
  const chosen = S.selected.size;
  text($("c-count"), fill(STR.courses.countSelected, { n: chosen, total }));
}

/* Select all / none, and the click on one chip. All three write the Set AND the chips through the
 * same normalised id, so `aria-pressed` and `"N de M selecionadas"` are two readings of one fact. */
function saveSelected() {
  try {
    localStorage.setItem(SELECTED_KEY, JSON.stringify([...S.selected]));
  } catch (err) {}
}

function setAllSelected(on) {
  S.selectionLoaded = true;
  S.selected.clear();
  for (const chip of document.querySelectorAll(".chip")) {
    const id = courseId(chip.dataset.courseId);
    if (on && id) S.selected.add(id);
    chip.setAttribute("aria-pressed", on && id ? "true" : "false");
  }
  saveSelected();
  renderSelectionCount((S.state && S.state.courses) || []);
  syncNavState();
}

function toggleCourse(chip) {
  S.selectionLoaded = true;
  const id = courseId(chip.dataset.courseId);
  if (!id) return;
  if (S.selected.has(id)) S.selected.delete(id);
  else S.selected.add(id);
  chip.setAttribute("aria-pressed", S.selected.has(id) ? "true" : "false");
  saveSelected();
  renderSelectionCount((S.state && S.state.courses) || []);
  syncNavState();
}

function setRunBusy(busy, phase) {
  const active = Boolean(busy);
  const step3Busy = active && (phase === "preview" || phase === "syncing");
  const coursesBusy = active && phase === "courses";
  const loginBusy = active && phase === "login";
  const step3 = $("view-step-3");
  if (step3) step3.dataset.running = step3Busy ? "true" : "false";
  if ($("p-run")) $("p-run").disabled = active;
  if ($("p-preview")) $("p-preview").disabled = active;
  if ($("p-refresh")) $("p-refresh").disabled = active;
  if ($("c-refresh")) {
    $("c-refresh").disabled = active;
    const iconEl = $("c-refresh").querySelector(".i");
    if (iconEl) iconEl.classList.toggle("spin", coursesBusy);
  }
  if ($("d-signin")) $("d-signin").disabled = loginBusy || (S.state && S.state.session && S.state.session.state === "ok");
  if ($("se-signin")) $("se-signin").disabled = loginBusy;
  if ($("p-cancel")) {
    $("p-cancel").disabled = !step3Busy;
    if (!step3Busy && $("p-cancel").lastElementChild) {
      text($("p-cancel").lastElementChild, STR.syncing.cancel);
    }
  }
  const heading = document.querySelector("#p-progress-card .card__title");
  if (heading && step3Busy) {
    text(heading, phase === "preview" ? STR.preview.running : STR.syncing.heading);
  }
}

function isSyncDone(run, lastRun) {
  const r = run || {};
  if (r.phase !== "done") return false;
  const kind = r.kind || (lastRun && lastRun.kind) || "";
  if (kind) return kind === "syncing";
  return Boolean(lastRun && lastRun.totals);
}

function renderRun(state) {
  const run = state.run || {};
  const preview = state.preview || S.preview;
  const busy = Boolean(run.running);
  S.phase = run.phase || "";
  S.syncDone = isSyncDone(run, state.last_run);

  show($("p-progress-card"), busy && (run.phase === "syncing" || run.phase === "preview"));
  setRunBusy(busy, run.phase);

  const hasSyncTotals = Boolean(state.last_run && state.last_run.totals);
  if (S.syncDone && (hasSyncTotals || preview)) {
    show($("p-done-card"), true);
    show($("p-error"), false);
    show($("p-cancelled"), false);
    const totals = (state.last_run && state.last_run.totals) || totalsFromPreview(preview);
    text($("p-done-summary"), summaryLine(totals));
    const freshCount = (totals.new || 0) + (totals.revised || 0);
    const wasFiled = Boolean(state.last_run && state.last_run.filed);
    show($("p-file-now"), freshCount > 0 && !wasFiled);
    text($("p-filed"), wasFiled ? STR.done.filed : (freshCount > 0 ? STR.done.notFiled : ""));
  } else if (run.phase === "cancelled") {
    show($("p-cancelled"), true);
    show($("p-done-card"), false);
    show($("p-error"), false);
  } else if (run.phase === "error") {
    show($("p-error"), true);
    text($("p-error-text"), errorMessage(run.error));
  } else {
    show($("p-done-card"), false);
    show($("p-error"), false);
    show($("p-cancelled"), false);
  }

  if (preview) renderPreview(preview);
}

function footerDoneLine(lastRun, totals) {
  const sec = lastRun && typeof lastRun.elapsed_s === "number" ? lastRun.elapsed_s : null;
  const bytes = lastRun && Number(lastRun.bytes) > 0 ? Number(lastRun.bytes) : 0;
  if (sec != null && sec > 0) {
    const seconds = sec.toFixed(1).replace(".", ",");
    if (bytes > 0) return fill(STR.done.finishedInWithSize, { seconds, size: humanBytes(bytes) });
    return fill(STR.done.finishedIn, { seconds });
  }
  return summaryLine(totals);
}

function totalsFromRun(lastRun) {
  const totals = lastRun && lastRun.totals;
  if (!totals || typeof totals !== "object") return null;
  return { new: totals.new || 0, revised: totals.revised || 0, unchanged: totals.unchanged || 0 };
}

/* The Pronto line, and the footer's copy of it. One function, because the two places that print
 * these counts had already drifted: the footer was reading a preview that had been zeroed. */
function summaryLine(totals) {
  const t = totals || {};
  return fill(STR.done.summary, {
    new: plural(t.new || 0, STR.done.counting.new[0], STR.done.counting.new[1]),
    revised: plural(t.revised || 0, STR.done.counting.revised[0], STR.done.counting.revised[1]),
    unchanged: plural(t.unchanged || 0, STR.done.counting.unchanged[0],
                      STR.done.counting.unchanged[1]),
  });
}

function totalsFromPreview(preview) {
  const counts = (preview && preview.counts) || {};
  return { new: counts.new || 0, revised: counts.revised || 0, unchanged: counts.unchanged || 0 };
}

function renderPreview(preview) {
  S.preview = preview;
  const counts = preview.counts || {};
  // Forecast vs result. After a real sync the table lists what landed, so the heading says so;
  // after a dry-run preview it still describes what is about to happen and keeps the primary CTA.
  const done = Boolean(S.syncDone);
  text($("p-title"), done ? STR.preview.resultHeading : STR.preview.heading);
  text($("p-hint"), done ? STR.preview.resultHint : STR.preview.hint);

  const rows = preview.rows || [];
  const availableKinds = new Set(rows.map((r) => r.kind));
  if (S.rowFilter !== "all" && !availableKinds.has(S.rowFilter)) S.rowFilter = "all";

  const strip = $("p-counts");
  strip.replaceChildren();
  if (availableKinds.size > 1) {
    const allPill = el("button", "count-pill");
    allPill.type = "button";
    allPill.setAttribute("aria-pressed", S.rowFilter === "all" ? "true" : "false");
    allPill.append(document.createTextNode(`${STR.preview.counts.all} `), el("b", null, rows.length));
    allPill.addEventListener("click", () => { S.rowFilter = "all"; renderPreview(S.preview); });
    strip.append(allPill);
  }
  for (const key of ["new", "revised", "unchanged", "skipped", "blind"]) {
    if (!counts[key]) continue;
    const filterable = key !== "unchanged" && availableKinds.has(key);
    if (filterable) {
      const pill = el("button", "count-pill");
      pill.type = "button";
      pill.setAttribute("aria-pressed", S.rowFilter === key ? "true" : "false");
      pill.append(document.createTextNode(`${resolve(`preview.counts.${key}`)} `), el("b", null, counts[key]));
      pill.addEventListener("click", () => {
        S.rowFilter = S.rowFilter === key ? "all" : key;
        renderPreview(S.preview);
      });
      strip.append(pill);
    } else {
      const item = el("span", "count-pill count-pill--static");
      item.append(document.createTextNode(`${resolve(`preview.counts.${key}`)} `), el("b", null, counts[key]));
      strip.append(item);
    }
  }

  const visibleRows = S.rowFilter === "all" ? rows : rows.filter((r) => r.kind === S.rowFilter);
  const body = $("p-rows");
  body.replaceChildren();
  const frag = document.createDocumentFragment();
  for (const row of visibleRows) {
    const tr = el("tr");
    const tdCourse = el("td", null, row.course);
    tdCourse.title = row.course || "";
    const tdSection = el("td", null, row.section);
    tdSection.title = row.section || "";
    const tdName = el("td", null, row.name);
    tdName.title = row.name || "";
    const tdSize = el("td", "col-size", row.size > 0 ? humanBytes(row.size) : "—");
    const kind = el("td", `kind kind--${row.kind}`, resolve(`preview.kind.${row.kind}`));
    tr.append(tdCourse, tdSection, tdName, tdSize, kind);
    frag.append(tr);
  }
  body.append(frag);
  show($("p-empty"), visibleRows.length === 0);
  if (visibleRows.length === 0) text($("p-empty"), STR.preview.empty);
  const truncated = $("p-truncated");
  const over = rows.length >= 500;
  show(truncated, over);
  if (over) text(truncated, fill(STR.preview.truncated, { n: rows.length }));

  const total = (counts.new || 0) + (counts.revised || 0);
  const primary = $("p-run");
  // One primary CTA per view: once Pronto is visible with `Abrir _INBOX` as primary, demote
  // "Sincronizar outra vez" to a secondary button so the screen has clear visual hierarchy.
  primary.classList.toggle("btn--primary", !done);
  if (done) {
    text(primary.lastElementChild, STR.done.again);
  } else if (total > 0) {
    text(primary.lastElementChild, total === 1 ? STR.preview.fileActionOne
                                               : fill(STR.preview.fileAction, { n: total }));
  } else {
    text(primary.lastElementChild, STR.preview.sync);
  }
  primary.dataset.action = "sync";
  primary.disabled = Boolean(S.state && S.state.run && S.state.run.running);
  // Never show duplicate "Pré-visualizar" and "Atualizar" buttons side by side: after a 0-item
  // preview, "Atualizar" replaces "Pré-visualizar" cleanly.
  const showRefresh = Boolean(preview) && total === 0 && !done;
  show($("p-refresh"), showRefresh);
  show($("p-preview"), !showRefresh);
}

/* Diff-patch progress rows by course key so existing DOM nodes survive 400 ms poll ticks and
 * GPU-composited scaleX transitions animate smoothly at 60 FPS instead of resetting every tick. */
function renderProgress(progress) {
  const box = $("p-progress");
  const items = progress || [];
  const wanted = new Set(items.map((item) => String(item.course)));
  for (const child of [...box.children]) {
    if (!wanted.has(child.dataset.course || "")) child.remove();
  }
  const existing = new Map();
  for (const child of box.children) existing.set(child.dataset.course || "", child);

  const nearBottom = (box.scrollHeight - box.scrollTop - box.clientHeight) < 48;
  let addedRow = false;

  for (const item of items) {
    const key = String(item.course);
    let row = existing.get(key);
    if (!row) {
      row = el("div", "progress__row");
      row.dataset.course = key;
      const nameNode = el("span", "progress__name", key);
      nameNode.title = key;
      const countNode = el("span", "progress__n");
      const bar = el("div", "bar");
      bar.append(el("div", "bar__fill"));
      row.append(nameNode, countNode, bar);
      box.append(row);
      addedRow = true;
    }
    text(row.children[1], fill(STR.syncing.perCourse, { done: item.done, total: item.total }));
    const bar = row.children[2];
    if (item.total > 0) {
      bar.className = "bar";
      const pct = Math.round(((item.done / item.total) * 100) / 5) * 5;
      bar.dataset.pct = String(Math.max(0, Math.min(100, pct)));
    } else if (item.finished) {
      bar.className = "bar";
      bar.dataset.pct = "100";
    } else {
      bar.className = "bar bar--indeterminate";
      delete bar.dataset.pct;
    }
    row.setAttribute("aria-label", fill(STR.a11y.progressOf, { done: item.done, total: item.total }));
  }
  if (addedRow && nearBottom) box.scrollTop = box.scrollHeight;
}

/* ------------------------------------------------------------------ log */
/* Append new lines incrementally via TextNode so a 2,000-line sync log never triggers full-buffer
 * string concatenation or reflow on every 400 ms poll tick. */
function appendLog(lines) {
  if (!lines || !lines.length) return;
  const pre = $("log");
  const nearBottom = (pre.scrollHeight - pre.scrollTop - pre.clientHeight) < 36;
  const prefix = S.logLines.length ? "\n" : "";
  S.logLines.push(...lines);
  if (S.logLines.length > 4000) {
    S.logLines = S.logLines.slice(-4000);
    pre.textContent = S.logLines.join("\n");
  } else {
    pre.append(document.createTextNode(prefix + lines.join("\n")));
  }
  if (nearBottom) pre.scrollTop = pre.scrollHeight;
  text($("drawer-n"), fill(STR.log.lines, { n: S.logLines.length }));
}

function openDrawer(open) {
  const drawer = $("drawer");
  drawer.dataset.open = open ? "true" : "false";
  $("drawer-btn").setAttribute("aria-expanded", open ? "true" : "false");
}

/* ------------------------------------------------------------------ errors */
function errorMessage(error) {
  if (!error) return STR.error.generic;
  if (typeof error === "string") return humanError(error);
  return humanError(error.message || "") || STR.error.generic;
}

/* The bridge and the engine both write in English, and a Python class name is not a sentence for
 * a person. Two jobs, in order:
 *   1. a known code becomes the PT-PT sentence for it;
 *   2. anything left that still LOOKS technical (FooError:, Traceback, "lost sys.stdin") is
 *      replaced by the generic line - the detail is already in the log drawer, where it belongs.
 * The banner never shows a traceback (28/11/2026). */
const ERROR_BY_CODE = {
  "sem-sessao": () => STR.states.session_expired.body,
  "sem-ucs": () => STR.error.noCourses,
  offline: () => STR.states.offline.body,
};

function humanError(message) {
  const raw = String(message || "").trim();
  if (!raw) return "";
  const known = ERROR_BY_CODE[raw];
  if (known) return known();
  if (/Traceback|lost sys\.|^\w*Error:|^\w*Exception\b|Errno \d+|File "\/|line \d+, in /.test(raw)) {
    return STR.error.generic;
  }
  return raw;
}

function handleError(error) {
  if (!error) return;
  S.lastError = error.code || "";
  const message = errorMessage(error);
  const byCode = {
    E_NO_BROWSER: () => { renderNoBrowser(S.state ? S.state.browser : { tried: [] });
                          setView("no-browser"); },
    E_NO_ROOT: () => setView("uni-missing"),
    E_SESSION: () => setView("session-expired"),
    E_OFFLINE: () => setView("offline"),
    E_LAYOUT: () => { text($("lc-body"), message); setView("layout-changed"); },
  };
  const handler = byCode[error.code];
  if (handler) { handler(); return; }
  // The banner only. The footer status bar stays quiet here: it used to repeat the same
  // "Não deu" twice on one screen (28/11/2026).
  show($("p-error"), true);
  text($("p-error-text"), message);
  setStatus("", "");
}

/* ------------------------------------------------------------------ polling */
function startPolling() {
  if (S.timer) return;
  S.timer = setInterval(tick, POLL_MS);
}

function stopPolling() {
  if (!S.timer) return;
  clearInterval(S.timer);
  S.timer = null;
}

async function tick() {
  const result = await call("poll", { cursor: S.cursor });
  if (!result.ok) return;
  S.cursor = result.log ? result.log.cursor : S.cursor;
  appendLog(result.log ? result.log.lines : []);
  const run = result.run || {};
  renderProgress(result.progress);

  if (run.running) {
    setRunBusy(true, run.phase);
    if (run.course && run.total) {
      setStatus(fill(STR.syncing.courseActive, {
        name: run.course, done: run.done || 0, total: run.total,
      }), "busy");
    } else {
      setStatus(run.phase === "preview" ? STR.preview.running : fill(STR.syncing.waiting), "busy");
    }
    show($("p-progress-card"), run.phase === "syncing" || run.phase === "preview");
    return;
  }
  stopPolling();
  setRunBusy(false, run.phase);
  if (run.phase === "done") {
    S.syncDone = isSyncDone(run, result.last_run);
    const kind = run.kind || (result.last_run && result.last_run.kind) || "";
    if (S.syncDone) {
      const totals = totalsFromRun(result.last_run) || totalsFromPreview(result.preview || S.preview);
      setStatus(footerDoneLine(result.last_run, totals), "ok");
      show($("p-done-card"), true);
    } else if (kind === "login") {
      setStatus(STR.session.active, "ok");
      show($("p-done-card"), false);
    } else if (kind === "courses") {
      setStatus(STR.courses.refreshed, "ok");
      show($("p-done-card"), false);
    } else {
      const counts = (result.preview && result.preview.counts) || {};
      const pending = (counts.new || 0) + (counts.revised || 0);
      setStatus(pending > 0 ? fill(STR.preview.fileAction, { n: pending }) : STR.preview.nothingNew, "ok");
      show($("p-done-card"), false);
    }
    show($("p-progress-card"), false);
  } else if (run.phase === "cancelled") {
    setStatus(STR.cancelled.heading, "warn");
    show($("p-cancelled"), true);
    show($("p-progress-card"), false);
  } else if (run.phase === "error") {
    setStatus(STR.error.heading, "error");
    show($("p-progress-card"), false);
    const code = run.error === "sem-sessao" ? "E_SESSION" : (run.error === "offline" ? "E_OFFLINE" : "E_RUN");
    handleError({ code, message: errorMessage(run.error) });
  } else {
    show($("p-progress-card"), false);
  }
  if (result.preview) renderPreview(result.preview);
  await refresh();
}

/* ------------------------------------------------------------------ actions */
async function refresh() {
  const state = await call("get_state");
  if (state.ok) {
    render(state);
    localStorage.setItem(FIRST_RUN_KEY, hasChosenFolder(state) ? "1" : "0");
  }
  return state;
}

async function chooseFolder() {
  const picked = await call("pick_folder", { kind: "uni_root" });
  if (!picked.ok) { handleError(picked.error); return null; }
  if (!picked.path) return null;
  const state = S.state || {};
  const profiles = (state.profiles || []).slice();
  const current = state.profile || {};
  if (profiles.length) {
    const target = profiles.find((p) => p.name === current.name) || profiles[0];
    target.uni_root = picked.path;
    target.default = true;
  } else {
    profiles.push({ name: "Moodle", uni_root: picked.path, default: true });
  }
  const saved = await call("save_settings", { profiles });
  if (!saved.ok) { handleError(saved.error); return null; }
  await refresh();
  return picked.path;
}

async function startPreview() {
  const ids = [...S.selected].map(courseId);
  if (!ids.length) { setStatus(STR.courses.emptySelection, "warn"); return; }
  setView("step-3");
  show($("p-done-card"), false);
  show($("p-error"), false);
  show($("p-cancelled"), false);
  setRunBusy(true, "preview");
  show($("p-progress-card"), true);
  setStatus(STR.preview.running, "busy");
  const result = await call("preview", { course_ids: ids });
  if (!result.ok) {
    setRunBusy(false, "");
    show($("p-progress-card"), false);
    handleError(result.error);
    return;
  }
  startPolling();
}

async function startSync() {
  const ids = [...S.selected].map(courseId);
  const counts = (S.preview && S.preview.counts) || {};
  if (!ids.length) { setStatus(STR.courses.emptySelection, "warn"); return; }
  show($("p-done-card"), false);
  show($("p-error"), false);
  show($("p-cancelled"), false);
  setRunBusy(true, "syncing");
  setStatus(fill(STR.syncing.waiting), "busy");
  const result = await call("sync", {
    course_ids: ids,
    auto_file: Boolean($("chk-auto-file") && $("chk-auto-file").checked),
  });
  if (!result.ok) {
    setRunBusy(false, "");
    handleError(result.error);
    return;
  }
  if (result.mode === "cached") {
    // The preview already answered: nothing new, so the bridge completed without opening a
    // browser. Say so in the footer and repaint, but do not start polling a run that never ran.
    setRunBusy(false, "done");
    setStatus(STR.preview.nothingNew, "ok");
    await refresh();
    return;
  }
  // A targeted sync fetches exactly the items the preview counted; a full one crawls every UC.
  show($("p-progress-card"), true);
  if (result.mode === "targeted") {
    setStatus(fill(STR.syncing.targeted, { n: result.targets || 0 }), "busy");
  } else {
    setStatus(fill(STR.syncing.waiting), "busy");
  }
  startPolling();
}

async function doLogin() {
  setStatus(STR.destination.signIn + "…", "busy");
  const result = await call("login");
  if (!result.ok) { handleError(result.error); return; }
  startPolling();
}

async function doSignOut() {
  if (!window.confirm(STR.destination.signOutConfirm)) return;
  setStatus(STR.destination.signingOut, "busy");
  const result = await call("sign_out");
  if (!result.ok) { handleError(result.error); return; }
  await refresh();
  setStatus("", "");
}

async function doCancel() {
  $("p-cancel").disabled = true;
  text($("p-cancel").lastElementChild, STR.syncing.cancelling);
  await call("cancel");
}

async function doFileNow() {
  const btn = $("p-file-now");
  if (btn) btn.disabled = true;
  setStatus(STR.done.filing, "busy");
  const result = await call("file_now");
  if (btn) btn.disabled = false;
  if (!result.ok) { handleError(result.error); return; }
  show($("p-file-now"), false);
  text($("p-filed"), STR.done.filed);
  setStatus(STR.done.filed, "ok");
  await refresh();
}

async function doCheckUpdates() {
  const btn = $("settings-check-update");
  if (btn) btn.disabled = true;
  settingsMessage(STR.settings.updates.checking, "");
  const result = await call("check_updates");
  if (btn) btn.disabled = false;
  if (!result.ok) {
    settingsMessage(errorMessage(result.error) || STR.settings.updates.failed, "error");
    return;
  }
  if (result.update_available) {
    settingsMessage(fill(STR.settings.updates.available, {
      latest: result.latest, current: result.current,
    }), "ok");
  } else {
    settingsMessage(fill(STR.settings.updates.upToDate, { version: result.current }), "ok");
  }
}

async function openFolder(which) {
  const result = await call("open_folder", { which });
  if (!result.ok) handleError(result.error);
}

/* ------------------------------------------------------------------ settings */
/* `tab` is optional: the "Alterar" buttons next to a browser label open straight on Browser.
 * Without it the panel keeps its default (Perfis), which is what the topbar button wants. */
function openSettings(tab) {
  S.settingsDraft = JSON.parse(JSON.stringify((S.state && S.state.settings) || {}));
  // Profiles are NOT in `settings` on the wire (they carry paths the rest of the panel does not
  // need); the draft keeps its own copy so an add/remove/rename survives a tab switch and is only
  // committed by Guardar (28/11/2026).
  S.profileDraft = JSON.parse(JSON.stringify((S.state && S.state.profiles) || []));
  renderSettings();
  selectTab(tab && $(`tab-${tab}`) ? tab : "profiles");
  show($("settings"), true);
  $(`tab-${S.settingsTab}`).focus();
}

/* One place decides which panel is visible, so the tabs and openSettings() cannot disagree. */
function selectTab(name) {
  S.settingsTab = name;
  for (const tab of document.querySelectorAll(".tab")) {
    const on = tab.dataset.tab === name;
    tab.setAttribute("aria-selected", on ? "true" : "false");
    show($(`panel-${tab.dataset.tab}`), on);
  }
}

function closeSettings() {
  show($("settings"), false);
  S.settingsDraft = null;
  S.profileDraft = null;
  text($("settings-msg"), "");
}

function renderSettings() {
  const draft = S.settingsDraft || {};
  const browser = draft.browser || {};
  $("s-browser-preferred").value = browser.preferred || "auto";
  $("s-session-mode").value = browser.session_mode || "persistent";
  // `browserName()` prefers the server's capitalised label ("Brave") and falls back to
  // capitalising the enum, so this line never prints "brave" mid-sentence (28/11/2026).
  text($("s-browser-found"), S.state && S.state.browser.found
    ? fill(STR.settings.browser.found, { name: browserName(S.state.browser) })
    : STR.settings.browser.none);

  const sync = draft.sync || {};
  $("s-delay").value = String(sync.delay_s == null ? 0.3 : sync.delay_s);
  text($("s-delay-value"), fill(STR.settings.sync.delayValue, { seconds: $("s-delay").value }));
  $("s-auto-file").checked = Boolean(sync.auto_file);
  $("s-skip-own").checked = Boolean(sync.skip_own_submissions);

  // Academic year: the select carries "auto"; the text box carries a concrete year like 2627.
  // Two controls because "auto" is not a number and a free-text field is where people type 2026.
  const year = String(draft.year || "auto");
  $("s-year").value = year === "auto" ? "auto" : "custom";
  $("s-year-custom").value = year === "auto" ? "" : year;
  $("s-year-custom").hidden = year === "auto";

  text($("settings-version"), S.state && S.state.version ? `v${S.state.version}` : "");
  const moodle = draft.moodle || {};
  $("s-moodle-url").value = moodle.base_url || "";
  $("s-moodle-url").placeholder = STR.settings.moodle.baseUrlPlaceholder;
  renderIdpHosts();

  renderProfiles();
  renderRouting();
  renderSkip();
}

function renderIdpHosts() {
  const box = $("s-idp-hosts");
  box.replaceChildren();
  const hosts = ((S.settingsDraft && S.settingsDraft.moodle) || {}).idp_hosts || [];
  hosts.forEach((host) => {
    const row = el("div", "row row--wrap s-row");
    const input = el("input", "control grow");
    input.type = "text";
    input.value = host;
    input.placeholder = STR.settings.moodle.idpPlaceholder;
    input.dataset.idpHost = host;
    input.setAttribute("aria-label", STR.settings.moodle.idpTitle);
    const remove = el("button", "btn btn--quiet");
    remove.type = "button";
    remove.append(icon("trash"));
    remove.setAttribute("aria-label", fill(STR.settings.moodle.idpRemoveOf, { host }));
    remove.addEventListener("click", () => {
      input.value = "";
      input.hidden = true;
      row.hidden = true;
    });
    row.append(input, remove);
    box.append(row);
  });
}

/* A profile row: name (editable), folder (read-only + picker), default radio, remove.
 * Every control writes straight into S.profileDraft; nothing is committed until Guardar. */
function renderProfiles() {
  const box = $("s-profiles");
  box.replaceChildren();
  const profiles = S.profileDraft || [];
  profiles.forEach((profile, index) => {
    const row = el("div", "row row--wrap s-row");
    row.dataset.index = String(index);

    const name = el("input", "control");
    name.type = "text";
    name.value = profile.name || "";
    name.dataset.profileName = String(index);
    name.setAttribute("aria-label", STR.settings.profiles.name);
    name.addEventListener("input", () => {
      profile.name = name.value;
      drawDefaultState();
    });

    const path = el("span", "path grow");
    text(path, profile.uni_root || STR.destination.noFolder);
    path.classList.toggle("path--empty", !profile.uni_root);

    const pick = el("button", "btn btn--quiet");
    pick.type = "button";
    pick.append(icon("folder"), el("span", null, STR.destination.change));
    pick.setAttribute("aria-label", fill(STR.settings.profiles.pickFolder, { name: profile.name }));
    pick.addEventListener("click", async () => {
      const result = await call("pick_folder", { kind: "uni_root" });
      if (!result.ok) { settingsMessage(STR.settings.saveError, "error"); return; }
      if (!result.path) return;              // the user cancelled: keep the old folder
      profile.uni_root = result.path;
      renderProfiles();
    });

    const isDefault = el("input");
    isDefault.type = "radio";
    isDefault.name = "s-default-profile";
    isDefault.checked = Boolean(profile.default);
    isDefault.dataset.profileDefault = String(index);
    isDefault.setAttribute("aria-label",
      fill(STR.settings.profiles.makeDefaultOf, { name: profile.name || "?" }));
    isDefault.addEventListener("change", () => {
      for (const item of profiles) item.default = item === profile;
      drawDefaultState();
    });

    const remove = el("button", "btn btn--quiet");
    remove.type = "button";
    remove.append(icon("trash"));
    remove.setAttribute("aria-label", fill(STR.settings.profiles.removeOf, { name: profile.name }));
    // The last profile is the app's only `uni/`: removing it would leave nowhere to sync.
    remove.disabled = profiles.length <= 1;
    remove.addEventListener("click", () => {
      if (profiles.length <= 1) return;
      const wasDefault = Boolean(profile.default);
      profiles.splice(index, 1);
      if (wasDefault && profiles.length) profiles[0].default = true;
      renderProfiles();
    });

    row.append(name, path, pick, isDefault, remove);
    box.append(row);
  });
  drawDefaultState();
}

/* A radio group has to have exactly one checked item; after a remove or a rename the DOM is
 * rebuilt, so the checked state is re-derived from the draft instead of trusted. */
function drawDefaultState() {
  const profiles = S.profileDraft || [];
  if (profiles.length && !profiles.some((p) => p.default)) profiles[0].default = true;
  for (const input of document.querySelectorAll("[data-profile-default]")) {
    const index = Number(input.dataset.profileDefault);
    input.checked = Boolean(profiles[index] && profiles[index].default);
  }
  for (const button of document.querySelectorAll("#s-profiles [aria-label]")) {
    if (button.tagName === "BUTTON" && button.textContent === "" ) button.disabled = profiles.length <= 1;
  }
  $("s-profile-add").disabled = false;
}

/* A routing row: UC code -> folder inside classes/. Both editable, plus a remove button. */
function renderRouting() {
  const box = $("s-routing");
  box.replaceChildren();
  const routing = (S.settingsDraft && S.settingsDraft.routing) || {};
  for (const [code, folder] of Object.entries(routing)) {
    const row = el("div", "row row--wrap s-row");
    row.dataset.routingRow = code;

    const codeInput = el("input", "control");
    codeInput.type = "text";
    codeInput.value = code;
    codeInput.size = 6;
    codeInput.dataset.routingCode = code;
    codeInput.setAttribute("aria-label", STR.settings.routing.code);

    const folderInput = el("input", "control grow");
    folderInput.type = "text";
    folderInput.value = folder;
    folderInput.dataset.routingValue = code;
    folderInput.setAttribute("aria-label", fill(STR.settings.routing.folderOf, { code }));

    const remove = el("button", "btn btn--quiet");
    remove.type = "button";
    remove.append(icon("trash"));
    remove.setAttribute("aria-label", fill(STR.settings.routing.removeOf, { code }));
    remove.addEventListener("click", () => {
      const next = {};
      for (const input of document.querySelectorAll("[data-routing-value]")) {
        const key = input.closest(".s-row").querySelector("[data-routing-code]").value.trim();
        if (key && key !== code) next[key] = input.value.trim();
      }
      S.settingsDraft.routing = next;
      renderRouting();
    });

    row.append(codeInput, folderInput, remove);
    box.append(row);
  }
}

/* A skip row: one name prefix per input, each removable. */
function renderSkip() {
  const box = $("s-skip");
  box.replaceChildren();
  const patterns = ((S.settingsDraft && S.settingsDraft.sync) || {}).skip_url_patterns || [];
  patterns.forEach((pattern, index) => {
    const row = el("div", "row row--wrap s-row");
    const input = el("input", "control grow");
    input.type = "text";
    input.value = pattern;
    input.dataset.skip = pattern;
    input.setAttribute("aria-label", STR.settings.sync.skipPattern);
    const remove = el("button", "btn btn--quiet");
    remove.type = "button";
    remove.append(icon("trash"));
    remove.setAttribute("aria-label", fill(STR.settings.sync.skipRemove, { pattern }));
    remove.addEventListener("click", () => {
      input.value = "";
      input.dataset.skip = "\u0000removed";
      row.hidden = true;
      input.hidden = true;
      remove.hidden = true;
    });
    row.append(input, remove);
    box.append(row);
  });
}

/* Read the panel back into a settings payload. `profiles` is included, which is what makes the
 * Profis tab actually persist: without it Guardar saved every tab except that one (28/11/2026). */
function collectSettings() {
  const draft = S.settingsDraft || {};
  const routing = {};
  for (const row of document.querySelectorAll("[data-routing-row]")) {
    const codeInput = row.querySelector("[data-routing-code]");
    const valueInput = row.querySelector("[data-routing-value]");
    const code = (codeInput.value || "").trim();
    const folder = (valueInput.value || "").trim();
    if (code && folder) routing[code] = folder;
  }
  const skip = [];
  for (const input of document.querySelectorAll("[data-skip]")) {
    if (input.hidden) continue;
    const value = input.value.trim();
    if (value) skip.push(value);
  }
  const yearSelect = $("s-year").value;
  const custom = ($("s-year-custom").value || "").trim();
  const year = yearSelect === "auto" ? "auto" : (/^\d{4}$/.test(custom) ? custom : "");
  const idpHosts = [];
  for (const input of document.querySelectorAll("[data-idp-host]")) {
    if (input.hidden) continue;
    const value = input.value.trim();
    if (value) idpHosts.push(value);
  }
  const moodleUrl = ($("s-moodle-url").value || "").trim().replace(/\/+$/, "");
  const profiles = (S.profileDraft || []).map((profile) => ({
    name: (profile.name || "").trim(),
    uni_root: profile.uni_root || "",
    default: Boolean(profile.default),
  }));
  const payload = {
    routing,
    profiles,
    browser: {
      preferred: $("s-browser-preferred").value,
      session_mode: $("s-session-mode").value,
    },
    sync: {
      delay_s: Number($("s-delay").value),
      auto_file: $("s-auto-file").checked,
      skip_own_submissions: $("s-skip-own").checked,
      skip_url_patterns: skip,
    },
    year: year || (draft.year || "auto"),
  };
  if (moodleUrl) payload.moodle = { base_url: moodleUrl, idp_hosts: idpHosts };
  return payload;
}

function settingsMessage(message, kind) {
  const node = $("settings-msg");
  text(node, message);
  node.dataset.kind = kind || "";
}

async function saveSettings() {
  const payload = collectSettings();
  // Validate in the page first: the bridge would refuse these anyway, and a red line under the
  // field is clearer than a message in the footer (28/11/2026).
  const badProfile = payload.profiles.find((p) => !p.name || !p.uni_root);
  if (badProfile) { settingsMessage(STR.settings.profiles.needNameAndFolder, "error"); return; }
  if (payload.moodle && !payload.moodle.base_url.startsWith("https://")) {
    settingsMessage(STR.settings.moodle.urlInvalid, "error");
    return;
  }
  if (payload.year === "" ) { settingsMessage(STR.settings.yearInvalid, "error"); return; }
  if (!payload.profiles.some((p) => p.default)) {
    settingsMessage(STR.settings.profiles.needOne, "error");
    return;
  }
  const result = await call("save_settings", payload);
  if (!result.ok) {
    settingsMessage(`${STR.settings.saveError} ${errorMessage(result.error)}`, "error");
    return;
  }
  settingsMessage(STR.settings.saved, "ok");
  await refresh();
  // Guardar re-seeds both drafts from what the bridge actually stored, so a field the backend
  // normalised (a trimmed name, a coerced delay) is shown as saved, not as typed.
  S.settingsDraft = JSON.parse(JSON.stringify((S.state && S.state.settings) || {}));
  S.profileDraft = JSON.parse(JSON.stringify((S.state && S.state.profiles) || []));
  renderSettings();
}

/* ------------------------------------------------------------------ wiring */
function wire() {
  document.addEventListener("click", (event) => {
    const chip = event.target.closest(".chip");
    if (!chip) return;
    toggleCourse(chip);
  });

  $("btn-settings").addEventListener("click", () => openSettings());
  $("btn-theme").addEventListener("click", toggleTheme);
  function syncMaxButton(isMax) {
    const iconNode = $("win-max-icon");
    if (iconNode) iconNode.setAttribute("data-icon", isMax ? "restore" : "maximize");
    const btn = $("win-max");
    if (btn) {
      const label = isMax ? STR.app.restore : STR.app.maximize;
      btn.title = label;
      btn.setAttribute("aria-label", label);
    }
  }
  async function toggleMaximize() {
    const res = await call("window_action", { action: "toggle_maximize" });
    if (res.ok) syncMaxButton(Boolean(res.maximized));
  }
  $("win-min").addEventListener("click", () => call("window_action", { action: "minimize" }));
  $("win-max").addEventListener("click", toggleMaximize);
  $("win-close").addEventListener("click", () => call("quit"));
  $("titlebar-drag").addEventListener("mousedown", (event) => {
    if (event.button !== 0) return;
    event.preventDefault();
    if (event.detail === 2) toggleMaximize();
    else if (event.detail === 1) call("window_action", { action: "drag_start" });
  });
  window.addEventListener("resize", () => {
    const looksMax = window.outerWidth >= screen.availWidth && window.outerHeight >= screen.availHeight;
    syncMaxButton(looksMax);
  });
  document.addEventListener("mousedown", (event) => {
    if (event.button !== 0) return;
    const edge = event.target.closest && event.target.closest("[data-resize]");
    if (edge) call("window_action", { action: "resize_start", edge: edge.dataset.resize });
  });
  $("settings-close").addEventListener("click", closeSettings);
  $("settings-cancel").addEventListener("click", closeSettings);
  $("settings-save").addEventListener("click", saveSettings);
  $("settings-check-update").addEventListener("click", doCheckUpdates);

  for (const tab of document.querySelectorAll(".tab")) {
    tab.addEventListener("click", () => selectTab(tab.dataset.tab));
  }

  $("d-pick").addEventListener("click", chooseFolder);
  $("fr-pick").addEventListener("click", chooseFolder);
  $("um-pick").addEventListener("click", chooseFolder);
  $("d-signin").addEventListener("click", doLogin);
  $("se-signin").addEventListener("click", doLogin);
  $("se-back").addEventListener("click", () => { setView("step-1"); });
  $("d-browser-change").addEventListener("click", () => openSettings("browser"));
  $("fr-browser-change").addEventListener("click", () => openSettings("browser"));
  $("d-signout").addEventListener("click", doSignOut);
  // The bridge deliberately cannot open an arbitrary path, so this opens the uni root: the
  // legacy profile is one folder inside it and the notice names it.
  $("d-legacy-open").addEventListener("click", () => openFolder("root"));

  $("c-all").addEventListener("click", () => setAllSelected(true));
  $("c-none").addEventListener("click", () => setAllSelected(false));
  $("c-refresh").addEventListener("click", async () => {
    setRunBusy(true, "courses");
    setStatus(STR.courses.refreshing, "busy");
    const result = await call("list_courses", { refresh: true });
    if (!result.ok) { setRunBusy(false, ""); handleError(result.error); return; }
    startPolling();
  });

  // One primary button, one job: Sincronizar. A preview first is optional and lives beside it, so
  // the common case - one new deck, download it - is one click and one pass (28/11/2026).
  $("p-run").addEventListener("click", startSync);
  $("p-preview").addEventListener("click", startPreview);
  $("p-refresh").addEventListener("click", startPreview);

  $("chk-auto-file").addEventListener("change", async () => {
    const on = $("chk-auto-file").checked;
    text($("chk-auto-file-hint"), on ? STR.preview.autoFileHint : STR.preview.autoFileOff);
    await call("save_settings", { sync: { auto_file: on } });
  });
  $("p-cancel").addEventListener("click", doCancel);
  $("p-open-inbox").addEventListener("click", () => openFolder("inbox"));
  $("p-file-now").addEventListener("click", doFileNow);
  $("p-open-classes").addEventListener("click", () => openFolder("classes"));
  $("p-error-logs").addEventListener("click", () => { openDrawer(true); openFolder("logs"); });
  $("lc-logs").addEventListener("click", () => { openDrawer(true); openFolder("logs"); });
  $("p-report").addEventListener("click", async () => {
    const result = await call("report", { format: "html" });
    if (!result.ok) { handleError(result.error); return; }
    setStatus(fill(STR.done.reportSaved, { path: result.path }), "ok");
  });

  $("drawer-btn").addEventListener("click", () => {
    openDrawer($("drawer").dataset.open !== "true");
  });

  $("nb-recheck").addEventListener("click", refresh);
  $("nb-settings").addEventListener("click", () => openSettings());
  $("off-retry").addEventListener("click", refresh);

  $("s-delay").addEventListener("input", () => {
    text($("s-delay-value"), fill(STR.settings.sync.delayValue, { seconds: $("s-delay").value }));
  });

  // The year select only chooses "auto" or "typed"; the text box is what carries 2627. Picking
  // "auto" hides and clears the box so a stale number cannot be saved behind an "Automático" label.
  $("s-year").addEventListener("change", () => {
    const auto = $("s-year").value === "auto";
    $("s-year-custom").hidden = auto;
    if (auto) { $("s-year-custom").value = ""; }
    else { $("s-year-custom").focus(); }
  });

  $("s-profile-add").addEventListener("click", () => {
    const profiles = S.profileDraft || (S.profileDraft = []);
    const base = STR.settings.profiles.newName;
    let name = base;
    let n = 2;
    while (profiles.some((p) => p.name === name)) name = `${base} ${n++}`;
    // A new profile starts on the folder already in use: a blank path would fail validation and
    // makes the common case - a second profile on the same uni/ - take two extra steps.
    const current = (profiles.find((p) => p.default) || profiles[0] || {}).uni_root || "";
    profiles.push({ name, uni_root: current, default: profiles.length === 0 });
    renderProfiles();
  });

  $("s-routing-add").addEventListener("click", () => {
    const box = $("s-routing");
    const row = el("div", "row row--wrap s-row");
    row.dataset.routingRow = "";
    const codeInput = el("input", "control");
    codeInput.type = "text";
    codeInput.size = 6;
    codeInput.placeholder = "ALG";
    codeInput.dataset.routingCode = "";
    codeInput.setAttribute("aria-label", STR.settings.routing.code);
    const folderInput = el("input", "control grow");
    folderInput.type = "text";
    folderInput.dataset.routingValue = "";
    folderInput.setAttribute("aria-label", STR.settings.routing.folder);
    const remove = el("button", "btn btn--quiet");
    remove.type = "button";
    remove.append(icon("trash"));
    remove.setAttribute("aria-label", STR.settings.routing.remove);
    remove.addEventListener("click", () => row.remove());
    row.append(codeInput, folderInput, remove);
    box.append(row);
    codeInput.focus();
  });

  $("s-idp-add").addEventListener("click", () => {
    const box = $("s-idp-hosts");
    const row = el("div", "row row--wrap s-row");
    const input = el("input", "control grow");
    input.type = "text";
    input.placeholder = STR.settings.moodle.idpPlaceholder;
    input.dataset.idpHost = "";
    input.setAttribute("aria-label", STR.settings.moodle.idpTitle);
    const remove = el("button", "btn btn--quiet");
    remove.type = "button";
    remove.append(icon("trash"));
    remove.setAttribute("aria-label", STR.settings.moodle.idpRemove);
    remove.addEventListener("click", () => row.remove());
    row.append(input, remove);
    box.append(row);
    input.focus();
  });

  $("s-skip-add").addEventListener("click", () => {
    const box = $("s-skip");
    const row = el("div", "row row--wrap s-row");
    const input = el("input", "control grow");
    input.type = "text";
    input.dataset.skip = "";
    input.setAttribute("aria-label", STR.settings.sync.skipPattern);
    const remove = el("button", "btn btn--quiet");
    remove.type = "button";
    remove.append(icon("trash"));
    remove.setAttribute("aria-label", STR.settings.sync.skipRemoveNew);
    remove.addEventListener("click", () => row.remove());
    row.append(input, remove);
    box.append(row);
    input.focus();
  });

  // Escape closes the panel, Tab is trapped inside it, and focus returns to where it came from.
  $("settings").addEventListener("keydown", (event) => {
    if (event.key === "Escape") { event.preventDefault(); closeSettings(); return; }
    if (event.key !== "Tab") return;
    const focusable = $("settings").querySelectorAll(
      "button:not(:disabled), input:not(:disabled), select:not(:disabled), [tabindex]:not([tabindex='-1'])");
    if (!focusable.length) return;
    const first = focusable[0];
    const last = focusable[focusable.length - 1];
    if (event.shiftKey && document.activeElement === first) { last.focus(); event.preventDefault(); }
    else if (!event.shiftKey && document.activeElement === last) { first.focus(); event.preventDefault(); }
  });

  document.addEventListener("keydown", (event) => {
    if (event.key === "Escape" && !$("settings").hidden) { closeSettings(); return; }
    if (event.key === "Escape" && $("drawer").dataset.open === "true") { openDrawer(false); return; }
    if ((event.ctrlKey || event.metaKey) && event.key === ",") {
      event.preventDefault();
      if ($("settings").hidden) openSettings();
      return;
    }
    if ((event.ctrlKey || event.metaKey) && event.key.toLowerCase() === "l") {
      event.preventDefault();
      openDrawer($("drawer").dataset.open !== "true");
      return;
    }
    if ((event.ctrlKey || event.metaKey) && event.key === "Enter"
        && S.view === "step-3" && $("settings").hidden && !$("p-run").disabled) {
      event.preventDefault();
      startSync();
    }
  });

  $("fr-start").addEventListener("click", async () => {
    const state = await refresh();
    if (!state || !hasChosenFolder(state)) { setStatus(STR.states.first_run.needFolder, "warn"); return; }
    setView("step-1");
  });
}

/* One function decides whether a move is allowed, and both the stepper and the footer ask it.
 * Forward motion has a precondition: you cannot preview with nothing selected. */
function canGo(target) {
  if (target <= 1) return true;
  if (!hasChosenFolder(S.state || {})) return false;
  if (target === 2) return true;
  return S.selected.size > 0;
}

async function goTo(target) {
  if (!Number.isInteger(target) || target < 1 || target > 3) return;   // no step 4
  if (target === 3) {
    // Step 3 is where you press Sincronizar; it does not crawl anything to open. A preview is
    // optional and lives on that step, so arriving here costs nothing (28/11/2026).
    if (!canGo(3)) {
      setStatus(STR.courses.emptySelection, "warn");
      return;
    }
    setView("step-3");
    return;
  }
  if (!canGo(target)) {
    setStatus(target === 3 ? STR.courses.emptySelection : STR.states.first_run.needFolder, "warn");
    return;
  }
  setView(`step-${target}`);
}

function wireSteps() {
  for (const button of document.querySelectorAll(".step")) {
    button.addEventListener("click", () => goTo(Number(button.dataset.step)));
  }
  $("btn-forward").addEventListener("click", () => goTo(S.step + 1));
}

/* ------------------------------------------------------------------ boot */
/* THEME FIRST, AND AT SCRIPT LOAD. `initTheme()` runs on the line below this function, not from
 * `boot()`: `boot()` awaits the bridge for up to 3 s, and a window that painted light for three
 * seconds and then flipped to dark is the flash this ordering exists to prevent. It is also why
 * `applyTheme()` guards every element lookup - the topbar is parsed by then, but nothing else is
 * promised. */
async function boot() {
  installIcons();
  applyStrings();
  wire();
  wireSteps();
  setView("first-run");
  text($("fr-browser"), STR.app.loading);

  // pywebview injects the bridge after the document is parsed: wait for its own event, with a
  // ceiling, exactly as scripts/probe-webview.* learned to do.
  const ready = await waitForBridge(3000);
  if (!ready) {
    // Headless preview (browser_exec), or a failed injection: draw the first-run card from the
    // locale text alone so the layout is still reviewable, and say nothing about the bridge.
    text($("fr-browser"), STR.states.first_run.browserNone);
    return;
  }
  await refresh();
  if (S.state && S.state.run && S.state.run.running) startPolling();
}

function waitForBridge(ceiling) {
  return new Promise((resolveReady) => {
    if (bridge()) { resolveReady(true); return; }
    const done = (value) => { window.removeEventListener("pywebviewready", onReady); resolveReady(value); };
    const onReady = () => done(true);
    window.addEventListener("pywebviewready", onReady);
    const started = Date.now();
    const timer = setInterval(() => {
      if (bridge()) { clearInterval(timer); done(true); }
      else if (Date.now() - started > ceiling) { clearInterval(timer); done(false); }
    }, 50);
  });
}

function humanBytes(bytes) {
  const n = Number(bytes) || 0;
  if (n < 1024) return `${n} B`;
  if (n < 1024 * 1024) return `${Math.round(n / 1024)} KB`;
  if (n < 1024 * 1024 * 1024) return `${(n / (1024 * 1024)).toFixed(1)} MB`;
  return `${(n / (1024 * 1024 * 1024)).toFixed(2)} GB`;
}

/* The mock surface used by the browser_exec pass, and by nothing else: it is attached only when
 * there is no real bridge AND the page was opened with `?mock=1`, so a shipped window can never
 * reach it. */
initTheme();
boot();
