# Architecture Overview

Moodle Hermes is a local-first Windows desktop application and CLI that synchronizes course files, external links, and inline text from any Moodle instance into a structured `uni/` directory tree.

## High-Level Component Diagram

```mermaid
flowchart TD
    User["User (Windows Desktop / CLI)"] --> UI["app/ui/ (WebView2 strict-CSP UI)"]
    User --> CLI["__main__.py (CLI entrypoint)"]
    UI -->|"window.pywebview.api (typed postMessage)"| API["app/api.py (16-method typed bridge)"]
    API --> Engine["engine/ (pull.py, filing.py)"]
    CLI --> Engine
    API --> Updates["updates.py (opt-in GitHub Releases check)"]
    Engine --> Browser["browser.py (Installed Edge/Chrome/Brave + cache/ephemeral lifecycle)"]
    Engine --> Watchdog["watchdog.py (PID-scoped cancel & stall watchdog)"]
    Engine --> Config["config.py (Atomic JSON schema & validation)"]
    Engine --> Paths["paths.py (safe_join, resolve_relative, AppDirs, UniPaths)"]
    API --> Logging["logging_setup.py (Rotating + redacting logs)"]
    Browser -->|"Playwright CDP (user's own browser)"| Moodle["University Moodle & SAML IdP"]
```

## Module Responsibilities & Dependency Direction

Dependencies flow strictly inward toward pure domain/utility modules (`_version.py`, `paths.py`, `config.py`):

| Layer | Modules | Responsibility |
|---|---|---|
| **Version SSOT** | `_version.py`, `__init__.py` | Canonical SemVer string and Windows 4-tuple used by `pyproject.toml`, CLI `--version`, UI Settings, and PyInstaller `VSVersionInfo`. |
| **Core Utilities & Validation** | `paths.py`, `config.py`, `logging_setup.py` | Platform directories (`%APPDATA%` / `%LOCALAPPDATA%`), `safe_join` containment, `normalize_uni_root` (`_INBOX` guard), filename sanitization, atomic config read/write, and secret-redacting log formatting. Zero browser or UI imports. |
| **Infrastructure Adapters** | `browser.py`, `watchdog.py`, `updates.py` | Installed Chromium discovery (Brave → Chrome → Edge), persistent cache pruning & ephemeral temp profiles, process-tree cancellation scoped by `--user-data-dir`, and manual GitHub Releases check. |
| **Sync & Filing Engine** | `engine/pull.py`, `engine/filing.py` | Moodle dashboard/course crawling (year-foldered or root-mounted Moodles, Moodle 4.x/5.x section selectors), polite rate-limited chunked header/module resolution with `429`/`503` backoff, atomic `.part` downloads with recursive MD5 deduplication, `00-LINKS.md` / `01-TEXTOS.md` generation, and opt-in filing into `classes/<UC>/moodle/`. |
| **Desktop Shell & CLI** | `__main__.py`, `app/main.py`, `app/api.py`, `app/report.py`, `app/win32.py`, `app/ui/*` | CLI command dispatch, frameless Windows 11 `pywebview` window over `file://`, Win32 DWM drag/resize helpers, HTML/JSON report export, 16-method typed JS bridge with background worker thread, and static strict-CSP Fluent UI. |

## Key Invariants

1. **Zero Open Ports:** The UI loads directly via `file://` in Edge WebView2 (`connect-src 'none'`).
2. **Thread Affinity:** Playwright's sync API runs exclusively on a single worker thread owned by `Api`; UI polling reads lock-protected state snapshots.
3. **Polite & Safe Moodle Access:**
   - Resource resolution captures `Last-Modified`, `Content-Length`, and `ETag` in a single pass and parses HTML-wrapped `/mod/resource/` pages in-place, avoiding redundant `HEAD` requests and sequential `page.goto()` fallbacks.
   - Concurrent in-page fetches are chunked into 9-module slices (`concurrency=3` for resources/modules, `4` for header-only `HEAD` checks) to emit live progress ticks and honor Cancel promptly, jitter-paced by `sync.delay_s`, and back off automatically on HTTP `429`/`503` (`Retry-After`) or WAF challenges.
   - Dry-run previews (`Pré-visualizar`) inspect metadata without downloading large file bodies, match existing files recursively inside `classes/<UC>/` subfolders, and hand resolved targets to `Sincronizar` for instant zero-crawl or targeted runs.
4. **Atomic Filesystem Operations:** Config, caches, manifests, and downloaded files write to temporary siblings and commit via `os.replace()`.
5. **Semantic Versioning SSOT:** Bump versions exclusively with `scripts/bump_version.py <patch|minor|major>`. `pyproject.toml`, `__init__.py`, CLI `--version`, UI Settings, and the compiled `MoodleHermes.exe` Windows version resource all derive automatically from `src/moodle_hermes/_version.py`.
