"""Live check against real YouTube. Skipped by default (`-m 'not live'`); run with `pytest -m live`.

The video is a stable, public, widely mirrored music video with official captions.
YouTube changes (caption formats, bot checks) are what this test exists to catch.
"""

import logging
import shutil
import wave
from pathlib import Path

import pytest
from fastmcp import Client

from mediascribe_mcp.config import load_settings
from mediascribe_mcp.logging_setup import logger
from mediascribe_mcp.server import build_server
from mediascribe_mcp.urls import parse_youtube_url
from mediascribe_mcp.youtube import YouTubeClient

PUBLIC_VIDEO = "https://www.youtube.com/watch?v=dQw4w9WgXcQ"


@pytest.mark.live
async def test_public_video_captions(tmp_path: Path) -> None:
    settings = load_settings(
        env={"MEDIASCRIBE_CACHE_DIR": str(tmp_path / "cache"), "MEDIASCRIBE_WHISPER_BACKEND": "off"}
    )
    async with Client(build_server(settings)) as client:
        result = await client.call_tool(
            "get_transcript", {"url": PUBLIC_VIDEO, "mode": "captions", "lang": "en"}
        )
    page = result.structured_content
    assert page is not None
    assert page["source"].startswith("youtube-captions")
    assert page["total_chars"] > 100


class _Collect(logging.Handler):
    def __init__(self) -> None:
        super().__init__(logging.DEBUG)
        self.messages: list[str] = []

    def emit(self, record: logging.LogRecord) -> None:
        self.messages.append(record.getMessage())


@pytest.mark.live
def test_public_video_audio_download(tmp_path: Path) -> None:
    """The Whisper path's download: real audio, converted to 16 kHz mono WAV.

    Also guards the JS runtime: yt-dlp warns (and may miss formats) without deno,
    which the ``yt-dlp[default,deno]`` dependency provides.
    """
    if shutil.which("ffmpeg") is None:
        pytest.skip("ffmpeg is not installed")
    settings = load_settings(
        env={"MEDIASCRIBE_CACHE_DIR": str(tmp_path / "cache"), "MEDIASCRIBE_WHISPER_BACKEND": "off"}
    )
    collect = _Collect()
    old_level = logger.level
    logger.addHandler(collect)
    logger.setLevel(logging.DEBUG)
    try:
        wav = YouTubeClient(settings).download_audio(
            parse_youtube_url(PUBLIC_VIDEO), tmp_path, settings.max_duration_min * 60
        )
    finally:
        logger.removeHandler(collect)
        logger.setLevel(old_level)
    assert wav.name == "audio.wav" and wav.is_file()
    with wave.open(str(wav)) as w:
        assert w.getframerate() == 16000 and w.getnchannels() == 1
        assert w.getnframes() / w.getframerate() > 60
    log = "\n".join(collect.messages)
    assert "No supported JavaScript runtime" not in log
