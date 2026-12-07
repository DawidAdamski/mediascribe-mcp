import logging

import pytest

from yt_transcript_mcp.logging_setup import configure_logging, logger


def test_redaction(capfd: pytest.CaptureFixture[str]) -> None:
    configure_logging("info", ["s3cret-token"])
    logger.info("token s3cret-token")
    out, err = capfd.readouterr()
    assert "token ***" in err
    assert "s3cret-token" not in err
    assert out == ""


def test_empty_and_none_secrets_ignored(capfd: pytest.CaptureFixture[str]) -> None:
    configure_logging("info", ["", None, "tok-123"])  # type: ignore[list-item]
    logger.info("a tok-123 b")
    _, err = capfd.readouterr()
    assert "a *** b" in err


def test_single_handler_after_reconfigure() -> None:
    configure_logging("info", [])
    configure_logging("debug", [])
    assert len(logger.handlers) == 1
    assert logger.level == logging.DEBUG
