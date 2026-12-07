<div align="center">
  <img src="assets/brand/png/logo-128.png" width="84" height="84" alt="Moodle Hermes logo">
  <h1>Moodle Hermes</h1>
  <p><strong>Pulls your course material out of Moodle and keeps it organised in a <code>uni/</code> tree — from a Windows window, or from the command line.</strong></p>
  <p>Zero stored credentials · <a href="LICENSE">MIT License</a> · Windows 10/11 &amp; CLI</p>
  <p><a href="https://github.com/FrozenProduction/moodle-hermes/actions/workflows/test.yml"><img src="https://github.com/FrozenProduction/moodle-hermes/actions/workflows/test.yml/badge.svg" alt="CI"></a></p>
</div>

It runs against your own account, in a browser window you can see, with **no stored credentials**. Point
it at any Moodle by setting `moodle.base_url` and `moodle.idp_hosts` in `config.json`: nothing in the code
assumes a particular university.

---

## Screenshots

The page in three steps, plus the settings sheet (theme follows your OS or the topbar toggle). Demo data
only: a generic `C:\Users\student\uni`, four anonymous courses, no real account. Regenerate them with
`scripts/make_screenshots.py`.

| Step 1 — destination & session | Step 2 — course selection |
|---|---|
| [![Step 1: destination and session](docs/screenshots/step1-destination-dark.png)](docs/screenshots/step1-destination-dark.png) | [![Step 2: course chips with new-item badges](docs/screenshots/step2-courses-dark.png)](docs/screenshots/step2-courses-dark.png) |
| **Step 3 — preview & sync** | **Definições** |
| [![Step 3: sync results and Pronto summary](docs/screenshots/step3-sync-dark.png)](docs/screenshots/step3-sync-dark.png) | [![Settings sheet](docs/screenshots/settings-dark.png)](docs/screenshots/settings-dark.png) |

`Sincronizar` works in one pass: no preview is required. What it just fetched appears as a table of
results, with the counts on the `Pronto` card.

## What it does

For every course on the Moodle dashboard it walks course → sections → activities and collects three
kinds of material:

| Kind | Example | Where it ends up |
|---|---|---|
| **Files** | lecture decks, exercise zips, sheets | `uni/classes/<UC>/moodle/` |
| **Links** | a Slides deck, a Colab notebook, a Drive folder | `moodle/00-LINKS.md` |
| **Text** | section summaries, labels, warnings, folder passwords | `moodle/_source/00-TEXTOS.md` |

- **Nothing is filed automatically.** Everything new lands in `uni/_INBOX/_MOODLE/<course>/<NN section>/`
  and stays there until it is filed. The app offers a checkbox (*"Arrumar nas UCs depois de sincronizar"*,
  default off) that runs `file` as a separate step after the sync; the CLI never files on its own.
- **A teacher's "File" item is found however Moodle serves it.** A resource module is a redirect to the
  file, and the tool follows that redirect on purpose, so it works whether the item was set to download,
  open, embed or pop up.
- **A resource that resolves to nothing is named**, not skipped in silence: the run prints it and the
  manifest lists it under `blind`.
- **De-duplication is by md5** over the class folders, any extra roots you configure and whatever is
  already staged. The same deck saved under another name is never downloaded twice.
- **A teacher's revision is never overwritten.** Same name with different bytes = the old copy moves to
  `moodle/_source/revisoes-<date>/` and the new one takes the name.
- **A re-run is cheap.** Each file's URL is remembered with its `Last-Modified`; the next run sends a small
  `HEAD` and downloads only what actually changed.
- **Not worth keeping** (exam-browser installers, your own uploads) is skipped at the URL, before any
  download — configure `sync.skip_url_patterns` to name them.

## Requirements

- **Windows 10/11** for the app, with the **WebView2 runtime** (present on every current Windows; the
  installer for it is at <https://developer.microsoft.com/microsoft-edge/webview2/>).
- **Python 3.12**, only to build. The build script refuses any other version and prints the install
  command. (3.12 is the newest version pywebview's Windows backend is tested on.)
- **A Chromium browser already installed** — Brave, Chrome or Edge. The app drives that browser through
  Playwright, so **no browser is ever downloaded**: the bundle ships the driver (`node` + `package/`),
  never a Chromium build.

## Quick Start (Windows build and install)

Both scripts are per-user. **No admin rights, no registry writes, no service.**

```powershell
git clone https://github.com/FrozenProduction/moodle-hermes.git
cd moodle-hermes

# 1. build -> dist\MoodleHermes\MoodleHermes.exe
powershell -ExecutionPolicy Bypass -File scripts\build-windows.ps1

# 2. install -> %LOCALAPPDATA%\Programs\MoodleHermes + Start Menu and Desktop shortcuts
powershell -ExecutionPolicy Bypass -File scripts\install.ps1
```

`build-windows.ps1` reuses `.venv` (create-or-reuse), installs the exact pins in `requirements.txt`, runs
`python -m moodle_hermes selftest` and `pytest -q tests -m "not browser"`, then packages from
`scripts\MoodleHermes.spec` and **verifies the produced tree**: the UI must be at
`_internal\moodle_hermes\app\ui` as real files, Playwright's driver must be present, and a bundled browser
fails the build. It prints every path it touches. Flags: `-Clean` (drop `.venv`, `build\`, `dist\` first),
`-SkipTests` (a smoke build — not for a release).

Then launch **Moodle Hermes** from the Start Menu (or the Desktop shortcut). First run asks for the `uni/`
folder and confirms the browser; after that it goes straight to the three steps: destination & session →
courses → preview & sync.

To try it without installing, run `dist\MoodleHermes\MoodleHermes.exe` directly.

## Running from source

```bash
py -3.12 -m venv .venv
.venv\Scripts\python -m pip install -r requirements.txt
.venv\Scripts\python -m moodle_hermes gui          # the window
.venv\Scripts\python -m moodle_hermes selftest     # the engine's offline checks
```

## Configuring for your university's Moodle

Nothing in the code names an institution. Three keys do all the work — open **Definições** in the app, or
edit `%APPDATA%\MoodleHermes\config.json` with the app closed:

```json
{
  "moodle": {
    "base_url": "https://moodle.your-university.example",
    "idp_hosts": ["idp.your-university.example", "login.your-university.example"]
  },
  "profiles": [
    { "name": "Default", "uni_root": "C:\\Users\\you\\uni", "default": true }
  ],
  "routing": { "ALG": "Algorithms", "OS": "Operating Systems" },
  "year": "auto"
}
```

| Key | What it means |
|---|---|
| `moodle.base_url` | The root of your Moodle. Must be `https://`. The academic year folder (`/2627/`) is appended automatically; `year` overrides the guess. |
| `moodle.idp_hosts` | The hostnames your single sign-on runs on. **Both** the IdP page and Moodle itself must be on `base_url`'s host or one of these, or the navigation is refused. Ask your IT desk for the SSO host if it is not obvious. |
| `routing` | Optional course-code → folder-name map for `classes/`. A code that is not listed falls back to the course's own name, so **an unknown course needs no code change**. |
| `profiles` | One `uni_root` per profile; exactly one is the default and is what opens on start. |

A config that fails validation never blocks the app: it is renamed to `config.bad-<timestamp>.json`,
defaults load, and the window says so.

Two things worth knowing before the first run:

- **Only your own account.** The tool reads the dashboard you are enrolled on and never posts anything.
- **`inspect` is the debugging tool.** If a course page ever stops being read correctly, run
  `python -m moodle_hermes inspect` — it dumps the pages the site really serves into
  `.hermes/moodle-inspect/`, so a fix is made from evidence rather than a guess.

## Command line

`python -m moodle_hermes <command>` — the same engine the window uses. The frozen
`MoodleHermes.exe` accepts the same commands (no arguments opens the window).

| Command | What it does |
|---|---|
| `sync` (default) | pull what is missing into `_INBOX/_MOODLE` |
| `courses` | list the courses it can see (read-only) |
| `login` | open a visible browser window and wait for the sign-in |
| `where` | every path it would touch, resolved (read-only) |
| `file` | file the inbox into the class folders |
| `inspect` | dump the pages the site really serves into `.hermes/moodle-inspect/` — for fixing a broken selector from evidence |
| `selftest` | naming, md5, mapping, escaping, validators — offline |
| `gui` | open the desktop window |

Flags: `--uni-dir PATH` (wins over `MOODLE_UNI` and the default profile), `--only ALG,NET`,
`--dry-run`, `--delay 0.5`, `--refresh`, `--year 2627`.

```
python -m moodle_hermes sync --only ALG
python -m moodle_hermes sync --dry-run
python -m moodle_hermes where --uni-dir C:\Users\you\uni
```

**A new UC needs no code change.** A course maps to `uni/classes/<UC name>/` — the routing table
(whatever codes you put in `routing`) first, then the course name minus a trailing parenthesised
degree suffix. Create the folder and the next filing uses it; until then its files wait in the inbox
and the run says so. The academic year comes from the calendar (`/2627/` now); `--year 2728`
overrides it.

## Where config and logs live

Nothing is hardcoded. The config is one JSON file, validated on load and written atomically:

| Path | Holds |
|---|---|
| `%APPDATA%\MoodleHermes\config.json` | profiles (`uni_root`), routing, `moodle.base_url` + `idp_hosts`, `year`, `browser`, `sync` |
| `%LOCALAPPDATA%\MoodleHermes\browser-profile\` | the browser profile — the Moodle session cookie, and nothing else |
| `%LOCALAPPDATA%\MoodleHermes\logs\` | rotating logs (`moodle-hermes.log`, plus `fatal.log` if the window ever fails to start) |

A **corrupt or invalid config never blocks the app**: it is renamed to `config.bad-<timestamp>.json`,
defaults are loaded, and the window shows a notice. The config **never holds a secret** — there is no
password field to leak one from.

The `uni/` root is resolved in this order: `--uni-dir` → `MOODLE_UNI` → the default profile → the folder
picker on first run.

### What it writes inside `uni/`

```
uni/
├── _INBOX/
│   ├── _MOODLE/<course>/<NN section>/     newly pulled, waiting to be filed
│   └── _nao-guardar-<date>/               dropped (installers, duplicates) — safe to delete
├── .moodle-downloads/                     where the browser drops a file mid-transfer
├── classes/<UC>/moodle/                   decks, zips, 00-LINKS.md
│   └── _source/
│       ├── snapshots/                     dated page dumps (history)
│       ├── revisoes-<date>/               superseded copies
│       └── 00-TEXTOS.md                   generated index
└── .hermes/
    ├── moodle-sync.json                   manifest of the last run
    ├── moodle-cache.json                  URL → md5 + validators (makes re-runs cheap)
    └── moodle-courses.json                course inventory
```

Run state stays where Hermes already reads it: `uni/.hermes/moodle-sync.json`.

## Security & Privacy by Design

The short version, and the test that holds each line in place:

- **No credential is stored, typed for me, logged, or written to disk.** Sign-in happens in a **visible
  browser window** on the real IdP page, so you can see exactly what is submitted and type the password
  there yourself. The window has no password field of its own and makes no automated sign-in attempt: the
  engine's in-memory `login_with_credentials()` is exercised only by the test suite, and nothing in the
  bridge can reach it.
- **The session lives in RAM only.** Moodle's `MoodleSession` and the IdP's cookies are held in memory
  for the life of the window, host-filtered on the way in and out, and wiped by *Terminar sessão* and by
  closing the window. They are never written to the config, the logs or the report.
- **Moodle is read-only.** `GET` requests for pages and files only: no form posts, no uploads, no
  submissions. Navigation and downloads are restricted to `base_url`'s host and `idp_hosts`; a foreign URL
  is recorded as a link and never fetched.
- **No network listener.** The window is a local `file://` page driven by pywebview over WebView2. There is
  no HTTP server, so no port is open on your machine.
- **Strict CSP, zero `innerHTML`.** `default-src 'self'; script-src 'self'; style-src 'self'; connect-src
  'none'`, no inline script, no inline style, no `on*` handler, no CDN. Every string from Moodle is written
  with `textContent`; the page builds markup with `createElement` only. `tests/test_ui_csp.py` greps for
  all of it.
- **The bridge is typed.** 13 named methods, each validating its own arguments, answering
  `{ok: true, …}` or `{ok: false, error: {code, message}}`. No generic `run`/`exec`/`eval`/`read_file`, and
  `open_folder` takes one of four enum values (`inbox`, `classes`, `logs`, `root`) — never a path from
  the page.
- **Path containment.** Every filename from Moodle is sanitised (`..`, separators, control characters,
  Windows reserved names, trailing dots/spaces, stem cut at 150 characters), every write goes through
  `safe_join`, and every resolved target must stay inside a configured root or the write is refused and
  logged — including via a symlink.
- **Downloads are atomic** (`.part` → md5 → `os.replace`), a stalled transfer is abandoned after 25 s of
  no progress, and `Cancelar` kills the browser tree it launched (identified by its own profile path, so a
  personal browser can never be selected).
- **No shell.** Zero `shell=True` and no process-creation code in the package: opening a folder is
  `os.startfile` on Windows.
- **Uses the browser you already have.** Brave, Chrome or Edge via Playwright — no bundled Chromium, no
  download at build or run time.
- **Logs are redacted** for cookies, `sesskey`, `token=`, `Authorization` and e-mail addresses, and
  **dependencies are pinned exactly** (`==`) and audited with `pip-audit`.

## Tests

```bash
python -m moodle_hermes selftest         # the engine's offline assertions
pytest -q tests -m "not browser"         # config, paths, filing, security, bridge, UI contract (~8 s)
pytest -q tests                          # adds the browser tests: page reading, login, downloads,
                                         # dedupe, revisions, the full sync flow
```

The browser tests need a Chromium. Point `PLAYWRIGHT_BROWSERS_PATH` at an existing download, or run
`playwright install chromium`. **Without one they are skipped, not failed.**

The suite also holds the checks that fail silently: `test_ui_csp.py` (no `unsafe-inline`, no inline
script/style/`on*`, no CDN, no `innerHTML`, every `data-str` key resolves, every icon exists, WCAG
contrast), `test_api.py` (the 13 methods and nothing else reach the page), `test_frozen_path.py` /
`test_entry_point.py` (the page resolves inside a PyInstaller bundle, and a crash writes `fatal.log`), and
`test_windows_scripts.py` (every `.ps1` parses; the uninstall prompts default to *No*).

A UI change is not verified by reading the HTML — it is verified by loading the page and checking the
bridge calls it makes.

## Uninstall

```powershell
powershell -ExecutionPolicy Bypass -File scripts\uninstall.ps1
```

It removes `%LOCALAPPDATA%\Programs\MoodleHermes` and both shortcuts, always. Then it **asks separately**
about `%APPDATA%\MoodleHermes` (config) and `%LOCALAPPDATA%\MoodleHermes` (browser session + logs), each
**defaulting to No** — an empty answer, an unreadable prompt or a non-interactive run all keep the data.
`-KeepData` answers No to both without asking; `-RemoveConfig` / `-RemoveData` answer Yes.

## Known limits

- Only the first chapter of a `mod/book` is captured.
- Forum **posts** are not pulled (the module's page text is); the thread **titles** are, and those often
  carry the news.
- **A quiz's own name is not always readable.** On a quiz page the header the tool reads carries the
  *course* name, so the index says `(nome não lido do Moodle)` instead of pretending otherwise.
- A link to a shared Drive folder is recorded as a link with its password beside it, not downloaded.
- A teacher replacing a file within the same second leaves `Last-Modified` unchanged; `--refresh` forces a
  full re-check.
- The build is not code-signed, so Windows SmartScreen warns on first launch (unsigned app, unknown
  publisher). The app itself makes no network request other than to Moodle and its IdP.
