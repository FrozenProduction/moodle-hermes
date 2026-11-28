"""Logging: rotating files, and a redactor that keeps secrets out of them.

§3E-6. Two jobs:

    setup(...)                     a rotating file handler in the app's log directory
    RedactingFormatter            scrubs cookies, sesskey, token parameters and e-mail addresses

The redactor is a formatter rather than a convention because a convention is what gets forgotten at
the one call site that matters.
"""
from __future__ import annotations

import logging
import logging.handlers
import re
from pathlib import Path

# Order matters: the specific patterns run before the generic ones, or the generic pattern eats
# the scheme word ("Bearer") and leaves the token it was meant to protect.
PATTERNS: tuple[tuple[re.Pattern, str], ...] = (
    # Authorization: Bearer <token>  ->  Authorization: [redacted]   (before the generic header rule)
    (re.compile(r"(?i)\b(authorization\s*:\s*)(?:bearer\s+)?[^\s,;]+"), r"\1[redacted]"),
    (re.compile(r"(?i)\b(bearer)\s+[A-Za-z0-9._\-+/=]+"), r"\1 [redacted]"),
    # MoodleSession=abc; MoodleSessionTest=def  ->  MoodleSession=[redacted]
    (re.compile(r"(?i)\b(moodle\s*session\w*|session\w*|jsessionid)(\s*[=:]\s*)[^;\s,]+"),
     r"\1\2[redacted]"),
    (re.compile(r"(?i)\b(sesskey|cookie|set-cookie)(\s*[=:]\s*)[^;\s,]+"),
     r"\1\2[redacted]"),
    (re.compile(r"(?i)([?&](?:token|access_token|id_token|wstoken|sesskey)=)[^&\s]+"),
     r"\1[redacted]"),
    (re.compile(r"\b[A-Za-z0-9._%+\-]+@[A-Za-z0-9.\-]+\.[A-Za-z]{2,}\b"), "[e-mail]"),
)


def redact(text: str) -> str:
    """Scrub a string. Idempotent: redacting twice changes nothing further."""
    out = text
    for pattern, replacement in PATTERNS:
        out = pattern.sub(replacement, out)
    return out


class RedactingFormatter(logging.Formatter):
    """A formatter that scrubs the final message. Applied to every handler the app installs."""

    def format(self, record: logging.LogRecord) -> str:
        return redact(super().format(record))


def setup(log_dir: Path, level: int = logging.INFO, name: str = "moodle_hermes",
          max_bytes: int = 512 * 1024, backups: int = 3) -> logging.Logger:
    """A rotating file handler plus a console handler, both redacting. Idempotent."""
    log_dir = Path(log_dir)
    log_dir.mkdir(parents=True, exist_ok=True)
    logger = logging.getLogger(name)
    logger.setLevel(level)
    logger.propagate = False

    target = str((log_dir / "moodle-hermes.log").resolve())
    for handler in list(logger.handlers):
        # Re-running setup (a new run, a test) must not stack handlers or duplicate lines.
        if getattr(handler, "_mh_target", None) == target:
            logger.removeHandler(handler)
            handler.close()

    formatter = RedactingFormatter("%(asctime)s %(levelname)-7s %(name)s: %(message)s")

    file_handler = logging.handlers.RotatingFileHandler(
        target, maxBytes=max_bytes, backupCount=backups, encoding="utf-8")
    file_handler.setFormatter(formatter)
    file_handler._mh_target = target                      # for the idempotence check above
    logger.addHandler(file_handler)

    console = logging.StreamHandler()
    console.setFormatter(formatter)
    console._mh_target = target
    logger.addHandler(console)
    return logger


def close(logger: logging.Logger) -> None:
    for handler in list(logger.handlers):
        logger.removeHandler(handler)
        try:
            handler.close()
        except Exception:
            pass
