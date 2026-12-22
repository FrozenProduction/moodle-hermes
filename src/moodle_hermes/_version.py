"""Single source of truth for Moodle Hermes Semantic Versioning (SemVer 2.0.0).

Version bumping rules:
  - PATCH (0.0.1): bug fixes, copy/icon tweaks, docs, security dependency pins.
  - MINOR (0.1.0): backwards-compatible features, speed/UI improvements, new settings.
  - MAJOR (1.0.0): breaking config schema/CLI changes or major architectural redesigns.
"""
from __future__ import annotations

__version__ = "1.1.0"


def version_tuple(version: str = __version__) -> tuple[int, int, int, int]:
    """Convert a SemVer string (e.g. '1.1.0' or '1.1.0-rc.1') to a Windows 4-tuple."""
    core = version.split("+", 1)[0].split("-", 1)[0]
    parts = [int(p) for p in core.split(".") if p.isdigit()]
    while len(parts) < 3:
        parts.append(0)
    return (parts[0], parts[1], parts[2], 0)
