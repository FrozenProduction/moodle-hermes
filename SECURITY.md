# Security Policy

## Core Security & Privacy Guarantees

Moodle Hermes is designed to operate strictly on your own university account with minimal privilege:

1. **Zero Stored Credentials** — Passwords and SSO tokens are never stored on disk, typed by the app, logged, or sent over the bridge. Authentication happens exclusively inside a visible browser window on your university's real Identity Provider (IdP) page.
2. **Host-Filtered RAM Session Cookies** — Active session cookies are filtered to `moodle.base_url` and `moodle.idp_hosts` on capture and injection, held only in process memory, and cleared on sign-out or window exit. In `ephemeral` session mode, even the Chromium profile directory is created in a temporary folder and deleted immediately after each run; in `persistent` mode, Chromium disk caches are pruned automatically after each run.
3. **Read-Only Against Moodle** — Only `GET` and `HEAD` requests are sent to Moodle. The app never posts forms, uploads files, or modifies submissions. External links are recorded in `00-LINKS.md` and never fetched.
4. **No Local HTTP Listener** — The desktop window loads a static local `file://` page inside Microsoft Edge WebView2 and communicates solely over `window.chrome.webview.postMessage`. No TCP port is opened.
5. **Strict Content Security Policy & Zero `innerHTML`** — The UI enforces `default-src 'self'; script-src 'self'; style-src 'self'; img-src 'self' data:; connect-src 'none'; base-uri 'none'; form-action 'none'; object-src 'none'`. All Moodle-derived strings are inserted via `textContent` and `document.createElement`.
6. **Typed, Allow-Listed Bridge** — JavaScript can only invoke the named methods listed in `Api.METHODS`. There are no generic `exec`, `eval`, `run`, `read_file`, or arbitrary path arguments.
7. **Path Containment & Atomic Writes** — Every remote filename is sanitized (traversal sequences, control chars, Windows reserved names, length cap) and resolved via `safe_join`, rejecting symlinks or paths escaping the configured root. Downloads write to `.part`, verify MD5, and move atomically via `os.replace`.
8. **Redacted Logs** — All log handlers pass through `RedactingFormatter`, scrubbing `Authorization`, `Bearer`, `MoodleSession`, `sesskey`, `Cookie`, token query parameters, and e-mail addresses.
9. **Opt-In Update Checks Only** — The app makes zero background network calls. Checking GitHub Releases happens only if you explicitly click **Verificar atualizações** in **Definições**.

## Reporting a Vulnerability

If you discover a security issue in Moodle Hermes, please **do not** open a public issue with exploit details.

Instead, use GitHub's private **Security Advisories** ("Report a vulnerability") on the repository, or contact the maintainer privately with:
- A concise description of the trust boundary crossed
- Minimal reproduction steps
- Affected version (`moodle-hermes --version`)

Confirmed issues are prioritized and patched as a SemVer **PATCH** release (`0.0.1`).
