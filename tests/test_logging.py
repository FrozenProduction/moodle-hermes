"""Log redaction and rotation (§3E-6)."""
from __future__ import annotations

import logging
from pathlib import Path

import pytest

from moodle_hermes import logging_setup
from moodle_hermes.logging_setup import redact, setup


@pytest.mark.parametrize("text,secrets", [
    ("Cookie: MoodleSession=abc123def; path=/", ["abc123def"]),
    ("MoodleSessionTest=deadbeef", ["deadbeef"]),
    ("sesskey=AbCdEf123", ["AbCdEf123"]),
    ("https://x/pluginfile.php?a=1&token=SECRET&b=2", ["SECRET"]),
    ("Authorization: Bearer eyJhbGciOi.abc.def", ["eyJhbGciOi"]),
    ("user is aluno@example.pt today", ["aluno@example.pt"]),
])
def test_secrets_are_redacted(text: str, secrets: list[str]):
    got = redact(text)
    assert got != text, "nothing was redacted"
    for secret in secrets:
        assert secret not in got, got
    assert "[redacted]" in got or "[e-mail]" in got, got


def test_the_parameter_name_is_kept_for_diagnosis():
    """The value goes; the name stays, so a log line still says what was scrubbed."""
    got = redact("https://x/pluginfile.php?a=1&token=SECRET&b=2")
    assert "token=" in got and "SECRET" not in got, got


def test_redaction_is_idempotent():
    once = redact("sesskey=abc token=xyz cookie=1 a@b.pt")
    assert redact(once) == once


def test_ordinary_text_survives():
    text = "2 section(s), 8 module(s) -> _INBOX/_MOODLE/TST - Test Course"
    assert redact(text) == text


def test_a_written_log_line_holds_no_secret(tmp_path: Path):
    logger = setup(tmp_path / "logs", level=logging.INFO, name="mh-test-write")
    logger.info("downloading with sesskey=SECRETKEY and cookie=abc; for aluno@example.pt")
    logging_setup.close(logger)

    written = (tmp_path / "logs" / "moodle-hermes.log").read_text(encoding="utf-8")
    assert "SECRETKEY" not in written
    assert "aluno@example.pt" not in written
    assert "[redacted]" in written


def test_setup_does_not_stack_handlers(tmp_path: Path):
    """Calling setup twice must not double every line."""
    first = setup(tmp_path / "logs", name="mh-test-idem")
    second = setup(tmp_path / "logs", name="mh-test-idem")
    assert first is second
    file_handlers = [h for h in second.handlers if isinstance(h, logging.handlers.RotatingFileHandler)]
    assert len(file_handlers) == 1, second.handlers

    second.info("one line")
    logging_setup.close(second)
    written = (tmp_path / "logs" / "moodle-hermes.log").read_text(encoding="utf-8")
    assert written.count("one line") == 1


def test_the_log_rotates(tmp_path: Path):
    logger = setup(tmp_path / "logs", name="mh-test-rotate", max_bytes=400, backups=2)
    for i in range(40):
        logger.info("line %02d %s", i, "x" * 40)
    logging_setup.close(logger)

    files = sorted(p.name for p in (tmp_path / "logs").iterdir())
    assert "moodle-hermes.log" in files
    assert any(".log.1" in name for name in files), files
