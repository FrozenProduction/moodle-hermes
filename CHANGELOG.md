# Changelog

All notable changes to **Moodle Hermes** are documented in this file.

This project adheres to [Semantic Versioning 2.0.0](https://semver.org/):
- **PATCH (`0.0.1`)**: bug fixes, copy/icon adjustments, documentation, security dependency updates.
- **MINOR (`0.1.0`)**: backwards-compatible features, performance improvements, UI/UX enhancements.
- **MAJOR (`1.0.0`)**: breaking config schema, CLI, or architectural changes.

## [Unreleased]

## [1.1.0] - 2026-12-22

### Added
- **Semantic Versioning SSOT** (`_version.py`, CLI `--version`, Settings footer badge, Windows `.exe` `VSVersionInfo` metadata, `scripts/bump_version.py`, and tag-triggered GitHub Release workflow).
- **New Windows 11 brand icon** (emerald M-folder mark with stacked document sheets, lightweight vector `logo.svg`, 9 Windows DPI frames in `icon.ico`, HiDPI topbar mark).
- **WAF-safe adaptive sync & fast preview**:
  - Single-pass `resolve` header capture and in-place HTML parsing for wrapped `/mod/resource/` pages eliminate duplicate `HEAD` requests and sequential `page.goto()` fallbacks.
  - Chunked 9-module batching (`concurrency=3` for resources/modules, `4` for lightweight `HEAD` checks) with polite jittered pacing, `429` / `503` `Retry-After` exponential backoff, and a WAF challenge circuit breaker.
  - Fast `fast=True` course-list refresh (`Atualizar a lista`) skipping redundant per-course page navigations.
  - Fast metadata-only dry-run `Pré-visualizar` (avoids downloading full file bodies just to list new files) with recursive subfolder deduplication across `classes/<UC>/`.
  - Headless sync when RAM session cookies are valid (visible browser only when interactive sign-in is required).
- **Future-proof & zero-hardcoding Moodle support**:
  - **Moodle URL & IdP Hosts** editable directly in **Definições** (no manual JSON editing required).
  - Automatic support for both year-foldered Moodles (e.g. `/2627/`) and root-mounted Moodles without year subfolders.
  - Moodle 4.5+/5.0 section DOM selectors (`[data-for="section"]`, `.course-section`) and unambiguous whole-phrase `class_folder()` fallback for renamed courses.
  - Automatic `_INBOX` / `_INBOX/_MOODLE` root-picker guard (`paths.normalize_uni_root()`) snapping accidental subfolder picks up to the parent `uni/` root.
- **Optional manual update check** (*Verificar atualizações*) in **Definições** — queries GitHub Releases only on explicit click.
- **UI/UX & 60 FPS polish**: diff-patched progress bars (zero flicker), GPU-composited `scaleX` progress animations, incremental log appending, small-screen Step 3 running collapse (zero card overlap or double scrollbars), interactive Step 3 count filter pills, file size column, cell tooltips, elapsed time/transfer telemetry, one-click *Arrumar nas UCs* on `Pronto`, keyboard shortcuts (`Ctrl+,`, `Ctrl+L`, `Ctrl+Enter`), and smooth Fluent 2 transitions (modal scrim fade, drawer expand/collapse, chip checkmark, progress row glide-in, refresh spinner).
- **Public documentation suite**: `docs/ARCHITECTURE.md`, `docs/CONFIGURATION.md`, `SECURITY.md`, `CONTRIBUTING.md`, `CHANGELOG.md`, and cross-OS GitHub Actions CI (`ubuntu-latest` + `windows-latest`).

### Fixed
- Wired `browser.session_mode = "ephemeral"` into `open_context()` so ephemeral mode truly uses a temporary directory wiped on exit.
- Wired `browser.prune_cache()` after browser close so persistent profiles no longer accumulate Chromium disk caches.
- Fixed CSS specificity bug where `.table td` overrode `.kind--new`, `.kind--revised`, `.kind--skipped`, and `.kind--blind` colors in Step 3.
- Fixed `config._quarantine()` falsely reporting a file rename when `os.replace()` fails under a Windows lock.
- Stopped dumping authenticated dashboard HTML into `.hermes/moodle-inspect/` during ordinary syncs (reserved for explicit `inspect` runs).
- Fixed `0/0` empty courses staying stuck in the indeterminate progress animation after completion.
- Fixed dry-run `Pré-visualizar` falsely showing the post-sync `Pronto` card and demoting the primary `Sincronizar N itens` button.
- Fixed `pull.configure()` ignoring `cfg["year"]` (academic year setting in **Definições**), and fixed `NameError` bugs in `cmd_login()` and `cmd_inspect()`.
- Fixed dry-run `Pré-visualizar` and revision detection missing files already organized into subfolders of `classes/<UC>/` (such as `materia/` or `avaliacao/`).
- Fixed `wait_courses()` 25 s dashboard timeout on modern Moodle 4 course views, reduced empty-course section wait from `15 s` to `3 s`, eliminated duplicate `/my/courses.php` reloads, recovered UTF-8 `Content-Disposition` filenames in dry-run previews, and eliminated dead sleep after prefetched dry-run items.
- Fixed `moodle-hermes file --dry-run` applying instead of running read-only, made `scripts/install.ps1` bust the Windows Explorer icon cache on upgrades (and stop running instances cleanly under `-Force`), and added an exact Python 3.12 PATH fallback in `scripts/build-windows.ps1` for CI runners.
- Fixed Step 3 duplicate `Pré-visualizar` + `Atualizar` buttons after 0-item previews, fixed post-login/post-refresh footer status falsely displaying `"Nada de novo"`, prevented background course refreshes from collapsing Step 3, disabled Step 3 action buttons during active runs, and ensured disk logs write through the rotating redacting logger.
- Removed obsolete WebView probe scripts and duplicated browser discovery code.

## [1.0.0] - 2026-12-06

### Added
- Initial public Windows desktop app (`pywebview` + WebView2) and CLI (`sync`, `courses`, `login`, `where`, `file`, `inspect`, `selftest`, `gui`).
- Frameless Windows 11 40 px integrated topbar with light/dark theme toggle and DWM rounded corners.
- Zero stored credentials, RAM-only host-filtered session cookies, strict `connect-src 'none'` CSP, typed JS bridge, `safe_join` path containment, atomic `.part` downloads, and log redaction.
- Per-user Windows build, install, and uninstall PowerShell scripts with no admin rights required.
