"""Live check against real YouTube. Skipped by default (`-m 'not live'`); run with `pytest -m live`.

The video is a stable, public, widely mirrored music video with official captions.
YouTube changes (caption formats, bot checks) are what this test exists to catch.
"""

from pathlib import Path

import pytest
from fastmcp import Client

from yt_transcript_mcp.config import load_settings
from yt_transcript_mcp.server import build_server

PUBLIC_VIDEO = "https://www.youtube.com/watch?v=dQw4w9WgXcQ"


@pytest.mark.live
async def test_public_video_captions(tmp_path: Path) -> None:
    settings = load_settings(
        env={"YTMCP_CACHE_DIR": str(tmp_path / "cache"), "YTMCP_WHISPER_BACKEND": "off"}
    )
    async with Client(build_server(settings)) as client:
        result = await client.call_tool(
            "get_transcript", {"url": PUBLIC_VIDEO, "mode": "captions", "lang": "en"}
        )
    page = result.structured_content
    assert page is not None
    assert page["source"].startswith("youtube-captions")
    assert page["total_chars"] > 100
