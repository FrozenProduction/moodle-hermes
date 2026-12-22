"""Config: one JSON file, validated on load, written atomically, never holding a secret.

    cfg, notice = load(path)        # a bad file is quarantined, defaults are returned, notice says so
    save(path, cfg)                 # temp file in the same directory + os.replace

The schema lives in DEFAULT and VALIDATORS. Adding a field means touching both, which is the
point: a field that is not validated is a field that silently holds anything.

DEFAULT is a WORKING starting point for any university, not this machine's settings: the host and
the routing codes here are placeholders. Point `moodle.base_url` and `moodle.idp_hosts` at your own
Moodle and the year folder, the IdP and the course folder names all follow - nothing else in the
code assumes a particular institution.
"""
from __future__ import annotations

import copy
import datetime
import json
import os
import re
from pathlib import Path

SCHEMA_VERSION = 1

DEFAULT: dict = {
    "schema_version": SCHEMA_VERSION,
    "moodle": {
        # Your Moodle's host, and the IdP hosts its SAML login bounces through. Both are matched
        # with sub-domains and are the ONLY hosts the engine will navigate to or download from.
        "base_url": "https://moodle.your-university.example",
        "idp_hosts": ["idp.your-university.example"],
    },
    "profiles": [],
    # Course-code -> class folder. Add your own codes; a course whose code is not here falls back
    # to its own name, so an unknown UC needs no code change.
    "routing": {},
    "year": "auto",
    "browser": {"preferred": "auto", "executable": None, "session_mode": "persistent"},
    "sync": {
        "delay_s": 0.3,
        "auto_file": False,
        "skip_own_submissions": False,
        # URLs matching any of these are recorded as links and never downloaded (installers,
        # exam-lockdown bundles, anything you never want on disk). Empty means "download all".
        "skip_url_patterns": [],
        # Extra folders inside uni/ to hash when checking whether a file is already held.
        "extra_md5_roots": [],
        "ignore_courses": [],
    },
    "filing": {
        # Route a generated document to a fixed place. `{today}` is filled with the run's date.
        "special_docs": [],
        "dest_overrides": [],
    },
}

ENUMS = {
    "browser.preferred": ("auto", "edge", "brave", "chrome"),
    "browser.session_mode": ("persistent", "ephemeral"),
}


class ConfigError(Exception):
    """The file could not be used. The caller quarantines it and carries on with defaults."""


def defaults() -> dict:
    return copy.deepcopy(DEFAULT)


def _is_str_list(value) -> bool:
    return isinstance(value, list) and all(isinstance(v, str) for v in value)


def _check(cfg: dict) -> list[str]:
    """Every problem, not just the first: a user fixing their config should see the whole list."""
    bad: list[str] = []
    if not isinstance(cfg, dict):
        return ["config is not an object"]
    if cfg.get("schema_version") != SCHEMA_VERSION:
        bad.append(f"schema_version must be {SCHEMA_VERSION}")

    moodle = cfg.get("moodle") or {}
    base = moodle.get("base_url")
    if not isinstance(base, str) or not re.match(r"^https://[^/\s]+", base):
        bad.append("moodle.base_url must be an https URL with a host")
    if not _is_str_list(moodle.get("idp_hosts")):
        bad.append("moodle.idp_hosts must be a list of host names")

    profiles = cfg.get("profiles")
    if not isinstance(profiles, list):
        bad.append("profiles must be a list")
    else:
        defaults_seen = 0
        for i, p in enumerate(profiles):
            if not isinstance(p, dict) or not isinstance(p.get("name"), str) or not p["name"].strip():
                bad.append(f"profiles[{i}] needs a non-empty name")
                continue
            root = p.get("uni_root")
            if not isinstance(root, str) or not root.strip():
                bad.append(f"profiles[{i}].uni_root must be a path")
            elif not Path(root).is_absolute():
                # A relative root would silently follow the working directory.
                bad.append(f"profiles[{i}].uni_root must be absolute")
            if not isinstance(p.get("default", False), bool):
                bad.append(f"profiles[{i}].default must be true or false")
            defaults_seen += p.get("default") is True
        if defaults_seen > 1:
            bad.append("only one profile may be the default")

    routing = cfg.get("routing")
    if not isinstance(routing, dict) or not all(
            isinstance(k, str) and isinstance(v, str) for k, v in routing.items()):
        bad.append("routing must map a code to a folder name")

    year = cfg.get("year")
    if not (year == "auto" or (isinstance(year, str) and re.fullmatch(r"\d{4}", year))):
        bad.append("year must be \"auto\" or four digits, e.g. \"2627\"")

    for dotted, allowed in ENUMS.items():
        section, key = dotted.split(".")
        value = (cfg.get(section) or {}).get(key)
        if value not in allowed:
            bad.append(f"{dotted} must be one of {', '.join(allowed)}")

    exe = (cfg.get("browser") or {}).get("executable")
    if exe is not None and not (isinstance(exe, str) and exe.strip()):
        bad.append("browser.executable must be null or a path")

    sync = cfg.get("sync") or {}
    delay = sync.get("delay_s")
    if not isinstance(delay, (int, float)) or isinstance(delay, bool) or not 0 <= float(delay) <= 10:
        bad.append("sync.delay_s must be a number between 0 and 10")
    if not isinstance(sync.get("auto_file", False), bool):
        bad.append("sync.auto_file must be true or false")
    if not isinstance(sync.get("skip_own_submissions", False), bool):
        bad.append("sync.skip_own_submissions must be true or false")
    for key in ("skip_url_patterns", "extra_md5_roots", "ignore_courses"):
        if not _is_str_list(sync.get(key)):
            bad.append(f"sync.{key} must be a list of strings")

    filing = cfg.get("filing") or {}
    docs = filing.get("special_docs")
    if not isinstance(docs, list):
        bad.append("filing.special_docs must be a list")
    else:
        for i, d in enumerate(docs):
            if not isinstance(d, dict) or not all(
                    isinstance(d.get(k), str) and d.get(k).strip() for k in ("match", "from", "dest")):
                bad.append(f"filing.special_docs[{i}] needs match, from and dest")
    overrides = filing.get("dest_overrides")
    if not isinstance(overrides, list) or not all(
            isinstance(d, dict) and isinstance(d.get("match"), str) and isinstance(d.get("dest"), str)
            for d in overrides):
        bad.append("filing.dest_overrides must be a list of {match, dest}")
    return bad


def _coerce(cfg: dict) -> dict:
    """Fill missing keys from the defaults, drop unknown ones. Validation runs after this."""
    out = defaults()

    def merge(target: dict, source) -> None:
        for key, value in (source or {}).items():
            if key not in target:
                continue                      # unknown keys are dropped, not carried
            if isinstance(target[key], dict) and isinstance(value, dict):
                merge(target[key], value)
            else:
                target[key] = value

    merge(out, cfg)
    out["schema_version"] = SCHEMA_VERSION
    # A profile list from an older file may carry no `default` flag at all: the first is default.
    if out["profiles"] and not any(p.get("default") for p in out["profiles"] if isinstance(p, dict)):
        for i, p in enumerate(out["profiles"]):
            if isinstance(p, dict):
                p["default"] = i == 0
    return out


def load(path: Path) -> tuple[dict, str | None]:
    """(config, notice). Never raises for a bad file: it quarantines and returns defaults."""
    path = Path(path)
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return defaults(), None
    except (OSError, ValueError) as exc:
        return defaults(), _quarantine(path, f"não foi possível ler a configuração: {exc}")

    cfg = _coerce(raw)
    problems = _check(cfg)
    if problems:
        return defaults(), _quarantine(path, "; ".join(problems))
    return cfg, None


def _quarantine(path: Path, reason: str) -> str:
    """Rename the unusable file out of the way so the next run starts from defaults."""
    stamp = datetime.datetime.now().strftime("%Y%m%d-%H%M%S")
    target = path.with_name(f"config.bad-{stamp}.json")
    moved = False
    try:
        os.replace(path, target)
        moved = True
    except OSError:
        moved = False
    if moved:
        return f"config inválida ({reason}). Foi guardada como {target.name} e voltámos aos valores por omissão."
    return f"config inválida ({reason}). Não foi possível movê-la; voltámos aos valores por omissão."


def save(path: Path, cfg: dict) -> None:
    """Atomic: a crash mid-write leaves either the old file or the new one, never half of each."""
    path = Path(path)
    problems = _check(cfg)
    if problems:
        raise ConfigError("; ".join(problems))
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(json.dumps(cfg, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    os.replace(tmp, path)


def resolve_uni_root(cfg: dict, flag: str | None = None) -> tuple[Path | None, str]:
    """--uni-dir, then MOODLE_UNI, then the default profile. ("", why) explains the outcome."""
    if flag:
        return Path(flag).expanduser(), "--uni-dir"
    env = os.environ.get("MOODLE_UNI")
    if env:
        return Path(env).expanduser(), "MOODLE_UNI"
    for profile in cfg.get("profiles") or []:
        if isinstance(profile, dict) and profile.get("default") and profile.get("uni_root"):
            return Path(profile["uni_root"]).expanduser(), f"perfil {profile['name']}"
    return None, ""


def set_default_profile(cfg: dict, name: str, uni_root: Path) -> dict:
    """Add or update a profile and make it the default. The only way a profile is written."""
    out = copy.deepcopy(cfg)
    for profile in out.get("profiles") or []:
        profile["default"] = profile.get("name") == name
    if not any(p.get("name") == name for p in out["profiles"]):
        out["profiles"].append({"name": name, "uni_root": str(uni_root), "default": True})
    else:
        for profile in out["profiles"]:
            if profile.get("name") == name:
                profile["uni_root"] = str(uni_root)
    return out
