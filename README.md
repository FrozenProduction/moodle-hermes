<div align="center">
  <img src="assets/brand/png/logo-128.png" width="96" height="96" alt="Moodle Hermes logo">
  <h1>Moodle Hermes</h1>
  <p><strong>Fast, safe Moodle course material sync for Windows — zero stored credentials, organized straight into your <code>uni/</code> folder.</strong></p>
  <p>
    <a href="https://github.com/FrozenProduction/moodle-hermes/actions/workflows/ci.yml"><img src="https://github.com/FrozenProduction/moodle-hermes/actions/workflows/ci.yml/badge.svg" alt="CI"></a>
    <a href="LICENSE"><img src="https://img.shields.io/badge/license-MIT-007A48.svg" alt="MIT License"></a>
    <img src="https://img.shields.io/badge/platform-Windows%2010%2F11%20%26%20CLI-007A48.svg" alt="Windows 10/11 & CLI">
    <img src="https://img.shields.io/badge/version-1.1.0-007A48.svg" alt="Version 1.1.0">
  </p>
</div>

Moodle Hermes drives the Chromium browser you already have installed (Brave, Chrome, or Edge), authenticates interactively on your university's real Single Sign-On (SSO/IdP) page with **zero stored credentials**, and downloads only new or revised course files, external links, and inline page text into a clean `uni/` structure.

Works with **any Moodle instance**: configure `moodle.base_url` and `moodle.idp_hosts` directly in **Definições** (or `config.json`).

---

## Screenshots

Three focused steps plus a fixed-height settings sheet (follows your OS light/dark theme or the topbar toggle). Demo data only; regenerate with `python scripts/make_screenshots.py`.

| Step 1 — destination & session | Step 2 — course selection |
|---|---|
| [![Step 1: destination and session](docs/screenshots/step1-destination-dark.png)](docs/screenshots/step1-destination-dark.png) | [![Step 2: course chips with new-item badges](docs/screenshots/step2-courses-dark.png)](docs/screenshots/step2-courses-dark.png) |
| **Step 3 — preview & sync** | **Definições** |
| [![Step 3: sync results and Pronto summary](docs/screenshots/step3-sync-dark.png)](docs/screenshots/step3-sync-dark.png) | [![Settings sheet](docs/screenshots/settings-dark.png)](docs/screenshots/settings-dark.png) |

---

## What It Collects

| Kind | Examples | Destination (after filing) |
|---|---|---|
| **Files** | Lecture slides, PDFs, exercise zips, spreadsheets | `uni/classes/<UC>/moodle/` |
| **Links** | Google Slides, Colab notebooks, Drive folders, videos | `uni/classes/<UC>/moodle/00-LINKS.md` |
| **Text** | Section summaries, labels, announcements, folder passwords | `uni/classes/<UC>/moodle/_source/00-TEXTOS.md` |

- **Safe staging first:** Everything lands in `uni/_INBOX/_MOODLE/<course>/<NN section>/`. Filing into `classes/` is opt-in (*"Arrumar nas UCs depois de sincronizar"* checkbox, one-click *"Arrumar nas UCs"* button on `Pronto`, or `moodle-hermes file`).
- **Fast & WAF-safe:** Single-pass header resolution and in-place HTML-wrapped `/mod/resource/` parsing eliminate duplicate `HEAD` requests and slow sequential navigations; fast course-list refresh loads enrolled UCs in seconds; polite jittered concurrency respects Moodle PHP session locking; built-in `429`/`503` `Retry-After` backoff and a WAF circuit breaker prevent rate-limit bans.
- **Fast, accurate previews:** *Pré-visualizar* classifies uncached files from response headers without downloading megabytes of file bodies, checks existing files recursively inside `classes/<UC>/` subfolders, and passes resolved targets straight to *Sincronizar* for instant zero-crawl or targeted downloads.
- **MD5 deduplication & teacher revision protection:** Duplicate files under any name are never saved twice; a revised file with the same name (even inside subfolders like `materia/` or `avaliacao/`) moves the older copy to `_source/revisoes-<date>/` instead of overwriting it.
- **Zero hardcoding & future-proof:** Works with both year-foldered Moodles (e.g. `/2627/`) and root-mounted Moodles, supports Moodle 4.x/5.x section markup, auto-routes renamed courses against existing `classes/` folders, and automatically guards against picking `_INBOX` instead of the `uni/` root.
- **Zero browser bloat:** Drives your installed Brave, Chrome, or Edge — never bundles or downloads Chromium. Persistent mode automatically prunes disk caches on exit; ephemeral mode runs in a temp directory deleted immediately on exit.

---

## Quick Start (Windows)

Per-user build and install — **no admin rights, no registry edits, no background service**.

### Requirements
- **Windows 10/11** with **WebView2 Runtime** (preinstalled on modern Windows; [download](https://developer.microsoft.com/microsoft-edge/webview2/)).
- **Python 3.12** (only to build from source).
- **Brave, Chrome, or Edge** already installed.

### Download Prebuilt Release (Recommended)

Download `MoodleHermes-v1.1.0-win64.zip` (and optional `.sha256` checksum) from [GitHub Releases](https://github.com/FrozenProduction/moodle-hermes/releases/latest), extract it, and run `MoodleHermes.exe` — no Python installation required.

### Build & Install From Source

```powershell
git clone https://github.com/FrozenProduction/moodle-hermes.git
cd moodle-hermes

# 1. Build -> dist\MoodleHermes\MoodleHermes.exe (runs selftest + pytest first)
powershell -ExecutionPolicy Bypass -File scripts\build-windows.ps1

# 2. Install -> %LOCALAPPDATA%\Programs\MoodleHermes + Start Menu & Desktop shortcuts
#    (pass -Force if Moodle Hermes is currently open to close and upgrade it automatically)
powershell -ExecutionPolicy Bypass -File scripts\install.ps1
```

### Run From Source

```powershell
py -3.12 -m venv .venv
.venv\Scripts\python -m pip install -r requirements.txt
$env:PYTHONPATH = "src"
.venv\Scripts\python -m moodle_hermes gui        # desktop window
.venv\Scripts\python -m moodle_hermes --version  # print SemVer
.venv\Scripts\python -m moodle_hermes selftest   # offline self-test
```

### Uninstall

```powershell
powershell -ExecutionPolicy Bypass -File scripts\uninstall.ps1
```

Removes `%LOCALAPPDATA%\Programs\MoodleHermes` and shortcuts, then prompts separately (default **No**) before touching `%APPDATA%\MoodleHermes` (config) or `%LOCALAPPDATA%\MoodleHermes` (profile/logs).

---

## Command Line

`MoodleHermes.exe` and `python -m moodle_hermes` expose the same CLI (launching with no arguments opens the GUI):

| Command | Description |
|---|---|
| `sync` *(default)* | Pull new/revised material into `uni/_INBOX/_MOODLE/` |
| `courses` | List enrolled courses (read-only) |
| `login` | Open a visible browser to sign in on your university IdP |
| `file` | File staged items from `_INBOX/_MOODLE/` into `classes/<UC>/moodle/` |
| `where` | Print every resolved config, log, profile, and `uni/` path (read-only) |
| `inspect` | Dump raw course/dashboard HTML to `.hermes/moodle-inspect/` for debugging selectors |
| `selftest` | Run offline engine invariants |
| `gui` | Launch the desktop window |

Common flags: `--uni-dir PATH`, `--only ALG,NET`, `--dry-run`, `--delay 0.3`, `--refresh`, `--year 2627`, `--version`.

---

## Security & Privacy by Design

Full threat model in [SECURITY.md](SECURITY.md):

- **Zero stored credentials:** Sign-in happens only in a visible browser on your university's real IdP.
- **Host-filtered RAM session cookies:** Captured only for `moodle.base_url` and `moodle.idp_hosts`, held in RAM, wiped on sign-out or window close.
- **No local HTTP server:** Static `file://` UI inside WebView2 over `postMessage` — zero open ports.
- **Strict CSP & zero `innerHTML`:** `connect-src 'none'`, no inline scripts/styles, no CDN, all DOM text via `textContent`.
- **Typed bridge:** 16 named, argument-validated methods in `Api.METHODS` (`open_folder` takes an enum, never a path).
- **Path containment & atomic writes:** Every write goes through `safe_join`, writes to `.part`, verifies MD5, and commits via `os.replace`.
- **Redacted logs & opt-in update checks:** Logs scrub cookies, `sesskey`, tokens, and emails. Checking GitHub Releases happens only if you explicitly click **Verificar atualizações** in **Definições**.

---

## Documentation

- [Configuration Reference](docs/CONFIGURATION.md) — university setup, profiles, routing, session modes, and filing rules
- [Architecture Overview](docs/ARCHITECTURE.md) — component diagram, module boundaries, rate-limit safety, and SemVer pipeline
- [Security Policy](SECURITY.md) — privacy guarantees and vulnerability reporting
- [Changelog](CHANGELOG.md) — release history (Semantic Versioning 2.0.0)
- [Contributing](CONTRIBUTING.md) — local setup, test gates, and version bumping

---

## Tests

```powershell
$env:PYTHONPATH = "src"
python -m moodle_hermes selftest
pytest -q tests -m "not browser"   # config, paths, filing, security, bridge, CSP, PowerShell scripts
pytest -q tests                    # adds Chromium integration tests (skipped cleanly if no Chromium)
```
