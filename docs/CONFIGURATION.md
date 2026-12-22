# Configuration Reference

Moodle Hermes stores all configuration in one atomic, schema-validated JSON file outside your `uni/` folder:

- **Windows:** `%APPDATA%\MoodleHermes\config.json`
- **Linux/macOS:** `~/.config/MoodleHermes/config.json`

Most settings can be edited directly inside **Definições** in the desktop app. Never store passwords or tokens in this file — authentication always happens live in your browser.

## Full Example

```json
{
  "schema_version": 1,
  "moodle": {
    "base_url": "https://moodle.your-university.example",
    "idp_hosts": [
      "idp.your-university.example",
      "login.your-university.example"
    ]
  },
  "profiles": [
    {
      "name": "Default",
      "uni_root": "C:\\Users\\you\\uni",
      "default": true
    }
  ],
  "routing": {
    "ALG": "Algorithms",
    "OS": "Operating Systems"
  },
  "year": "auto",
  "browser": {
    "preferred": "auto",
    "executable": null,
    "session_mode": "persistent"
  },
  "sync": {
    "delay_s": 0.3,
    "auto_file": false,
    "skip_own_submissions": false,
    "skip_url_patterns": ["SEB_", "SafeExamBrowser-"],
    "extra_md5_roots": [],
    "ignore_courses": []
  },
  "filing": {
    "special_docs": [],
    "dest_overrides": []
  }
}
```

## Field Reference

### `moodle`
- `base_url` *(string, `https://...`)* — Root URL of your Moodle portal. Academic year folders (e.g. `/2627/`) are detected automatically when used; root-mounted Moodles without year subfolders and URLs that already include a year segment also work automatically.
- `idp_hosts` *(string[])* — Allowed Single Sign-On (SAML/OIDC) hostnames. Navigation, login, and cookie capture are strictly confined to `base_url`'s host and `idp_hosts` (including subdomains).

### `profiles`
- List of `{ "name": string, "uni_root": absolute_path, "default": bool }`. Exactly one profile must have `"default": true`.
- Resolution priority: `--uni-dir` CLI flag → `MOODLE_UNI` environment variable → default profile → first-run folder picker.
- If you accidentally pick `uni/_INBOX` or `uni/_INBOX/_MOODLE` instead of `uni/`, Moodle Hermes automatically adjusts the path to the parent `uni/` root when sibling `classes/` or `.hermes/` folders exist.

### `routing`
- Optional map of `COURSE_CODE -> folder_name` inside `uni/classes/`.
- Unlisted courses automatically match an existing `uni/classes/<course name>/` folder (ignoring trailing parenthetical degree suffixes, with an unambiguous whole-phrase fallback if a future semester adds prefixes or suffixes). Unknown courses stay safely in `_INBOX/_MOODLE/`.

### `year`
- `"auto"` (computes the academic year starting in September, e.g. `2627`) or a 4-digit string (`"2627"`).

### `browser`
- `preferred` — `"auto"` (prefers Brave → Chrome → Edge), `"brave"`, `"chrome"`, or `"edge"`.
- `executable` — Optional explicit path to a Chromium-based browser binary.
- `session_mode`:
  - `"persistent"` *(default)* — Reuses `%LOCALAPPDATA%\MoodleHermes\browser-profile` and automatically prunes Chromium disk caches (`Cache`, `Code Cache`, `GPUCache`, etc.) on close.
  - `"ephemeral"` — Launches a fresh temporary directory deleted automatically after each run (leaves zero browser profile data on disk; requires signing in each session).

### `sync`
- `delay_s` *(0.0–10.0, default `0.3`)* — Base polite interval (with random jitter) between requests. Automatic `429`/`503` backoff always protects against rate limiting regardless of this value.
- `auto_file` *(bool, default `false`)* — When `true`, automatically moves newly staged files from `_INBOX/_MOODLE/` into `classes/<UC>/moodle/` after a successful GUI sync. The CLI never auto-files.
- `skip_own_submissions` *(bool, default `false`)* — Skips `/assignsubmission_file/` URLs (your own assignment uploads).
- `skip_url_patterns` *(string[])* — Filename prefixes or URL substrings to skip before downloading (e.g. exam lockdown browser installers).
- `extra_md5_roots` *(string[])* — Additional relative paths inside `uni/` included in MD5 deduplication.
- `ignore_courses` *(string[])* — Substrings of course names skipped during filing.

### `filing`
- `special_docs` — Route generated files from a matching course to a specific relative destination inside `uni/` (`{ "match": "...", "from": "01-TEXTOS.md", "dest": "path/{today}.md" }`).
- `dest_overrides` — Override destination folder for courses whose name doesn't match `routing` (`{ "match": "...", "dest": "FolderName" }`).

## Invalid Config Recovery

If `config.json` is malformed or fails schema validation, Moodle Hermes renames it to `config.bad-<timestamp>.json`, loads safe defaults, and displays a warning banner — it never crashes on startup.
