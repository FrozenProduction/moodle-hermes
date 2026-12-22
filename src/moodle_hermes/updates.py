"""Opt-in manual update check against GitHub Releases.

Security contract:
  - NEVER called automatically on startup or in the background.
  - Only runs when the user explicitly clicks "Verificar atualizações" in Definições.
  - Strictly read-only HTTPS GET to the single official GitHub Releases API endpoint.
  - Never downloads or executes binaries; only returns release metadata and the release page URL.
"""
from __future__ import annotations

import json
import ssl
import urllib.error
import urllib.request
from typing import Any

from ._version import __version__

REPO_SLUG = "FrozenProduction/moodle-hermes"
RELEASES_API_URL = f"https://api.github.com/repos/{REPO_SLUG}/releases/latest"
RELEASES_WEB_URL = f"https://github.com/{REPO_SLUG}/releases/latest"
TIMEOUT_S = 6.0


def parse_semver(raw: str) -> tuple[int, int, int] | None:
    """Parse 'v1.2.3' or '1.2.3-rc.1' into (major, minor, patch), or None if invalid."""
    text = str(raw or "").strip().lstrip("vV")
    core = text.split("+", 1)[0].split("-", 1)[0]
    parts = core.split(".")
    if len(parts) < 2 or not all(p.isdigit() for p in parts[:3]):
        return None
    nums = [int(p) for p in parts[:3]]
    while len(nums) < 3:
        nums.append(0)
    return (nums[0], nums[1], nums[2])


def is_newer(latest: str, current: str = __version__) -> bool:
    """True only when `latest` is strictly greater than `current` by SemVer."""
    a, b = parse_semver(latest), parse_semver(current)
    return bool(a and b and a > b)


def _ssl_context() -> ssl.SSLContext:
    """Prefer the native OS trust store when `truststore` is available; fall back to stdlib TLS."""
    try:
        import truststore  # type: ignore[import-not-found]
        return truststore.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    except Exception:
        return ssl.create_default_context()


def check_latest_release(current: str = __version__,
                         opener: Any = None,
                         timeout: float = TIMEOUT_S) -> dict[str, Any]:
    """Query GitHub Releases once and compare with `current`.

    `opener` is an injectable seam for offline unit tests (callable(request, timeout) -> bytes).
    """
    req = urllib.request.Request(
        RELEASES_API_URL,
        headers={
            "Accept": "application/vnd.github+json",
            "User-Agent": f"Moodle-Hermes/{current}",
        },
        method="GET",
    )
    try:
        if opener is not None:
            raw_bytes = opener(req, timeout=timeout)
        else:
            with urllib.request.urlopen(req, timeout=timeout, context=_ssl_context()) as resp:
                raw_bytes = resp.read(65536)
        data = json.loads(raw_bytes.decode("utf-8", errors="replace"))
    except urllib.error.HTTPError as exc:
        if exc.code == 404:
            return {
                "ok": True,
                "current": current,
                "latest": current,
                "update_available": False,
                "url": RELEASES_WEB_URL,
                "published_at": "",
            }
        raise RuntimeError(f"GitHub HTTP {exc.code}") from None
    except Exception as exc:
        raise RuntimeError(str(exc).splitlines()[0][:160]) from None

    tag = str(data.get("tag_name") or "").strip()
    latest = tag.lstrip("vV") or current
    html_url = str(data.get("html_url") or RELEASES_WEB_URL)
    if not html_url.startswith(f"https://github.com/{REPO_SLUG}/"):
        html_url = RELEASES_WEB_URL
    return {
        "ok": True,
        "current": current,
        "latest": latest,
        "update_available": is_newer(latest, current),
        "url": html_url,
        "published_at": str(data.get("published_at") or "")[:10],
    }
