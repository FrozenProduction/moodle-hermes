# Contributing to Moodle Hermes

Thank you for contributing! Keep pull requests focused, well-tested, and aligned with the repository's security and architecture invariants.

## Local Setup

Requires **Python 3.12+** (Windows packaging specifically pins Python 3.12):

```powershell
py -3.12 -m venv .venv
.venv\Scripts\python -m pip install -r requirements.txt
$env:PYTHONPATH = "src"
.venv\Scripts\python -m moodle_hermes selftest
.venv\Scripts\python -m pytest -q tests -m "not browser"
```

## Architecture & Code Rules

See [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md) for module boundaries. Key invariants enforced by tests:

- **English code & technical docs:** Keep Python/JS/CSS identifiers, comments, and technical docs in English. End-user UI strings live in `src/moodle_hermes/app/ui/strings.js` in European Portuguese (`PT-PT`).
- **Strict UI CSP:** Never add inline `<script>`, inline `<style>`, `style="..."`, `on*="..."`, `innerHTML`, `eval`, or remote URLs in `app/ui/`.
- **Typed Bridge:** Every public method on `Api` must be listed in `Api.METHODS`, validate arguments strictly, and return `{ok: true, ...}` or `{ok: false, error: {code, message}}`.
- **Path Safety:** Every write derived from remote data must go through `paths.safe_join()` or `paths.resolve_relative()`.

## Semantic Versioning

We follow **SemVer 2.0.0** with `src/moodle_hermes/_version.py` as the single source of truth:

```powershell
python scripts/bump_version.py patch   # bug fixes, docs, icon/copy tweaks (0.0.1)
python scripts/bump_version.py minor   # new backwards-compatible features (0.1.0)
python scripts/bump_version.py major   # breaking config/CLI/architecture changes (1.0.0)
```

Update `CHANGELOG.md` under `## [Unreleased]` in every PR.
