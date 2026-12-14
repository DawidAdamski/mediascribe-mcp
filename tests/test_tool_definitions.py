"""The tool definitions are what a model sees when it picks a tool: keep them complete and true."""

import re
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any

import pytest
from fastmcp import Client

from mediascribe_mcp import server
from mediascribe_mcp.config import load_settings
from mediascribe_mcp.errors import InvalidUrlError
from mediascribe_mcp.urls import parse_youtube_url

# Parameter names and result fields that look like tool names in the texts.
_TOOL_LIKE = re.compile(r"\b(?:get|start|export|transcribe|playlist|video|job|server)_[a-z]+\b")
_NOT_TOOLS = {"job_id", "video_id", "playlist_id"}


@pytest.fixture
async def tools(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> AsyncIterator[dict[str, Any]]:
    media = tmp_path / "media"
    media.mkdir()
    monkeypatch.setenv("MEDIASCRIBE_CACHE_DIR", str(tmp_path / "cache"))
    monkeypatch.setenv("MEDIASCRIBE_WHISPER_BACKEND", "off")
    monkeypatch.setenv("MEDIASCRIBE_MEDIA_DIRS", str(media))
    monkeypatch.setenv("MEDIASCRIBE_PLAYLIST_LIMIT", "7")
    monkeypatch.setenv("MEDIASCRIBE_PLAYLIST_MAX", "33")
    async with Client(server.build_server(load_settings())) as client:
        yield {t.name: t for t in await client.list_tools()}


def _props(tool: Any) -> dict[str, Any]:
    schema = tool.input_schema
    return dict(schema.get("properties", {}))


async def test_every_parameter_is_described(tools: dict[str, Any]) -> None:
    missing = [
        f"{name}.{param}"
        for name, tool in tools.items()
        for param, spec in _props(tool).items()
        if not spec.get("description")
    ]
    assert missing == []


async def test_descriptions_name_only_existing_tools(tools: dict[str, Any]) -> None:
    for name, tool in tools.items():
        texts = [tool.description, *(p["description"] for p in _props(tool).values())]
        found = {m for text in texts for m in _TOOL_LIKE.findall(text)} - _NOT_TOOLS
        assert found <= set(tools), name


async def test_optional_tool_is_not_advertised_by_others(tools: dict[str, Any]) -> None:
    """transcribe_file exists only over stdio with media folders."""
    for name, tool in tools.items():
        if name != "transcribe_file":
            assert "transcribe_file" not in tool.description, name


async def test_every_tool_points_to_its_alternative(tools: dict[str, Any]) -> None:
    for name, tool in tools.items():
        if name == "server_status":
            continue
        others = set(_TOOL_LIKE.findall(tool.description)) & (set(tools) - {name})
        assert others, f"{name} does not say which tool to use instead or next"


async def test_descriptions_stay_short(tools: dict[str, Any]) -> None:
    for name, tool in tools.items():
        own = tool.description.removesuffix(server.UNTRUSTED_NOTE)
        assert 80 <= len(own) <= 750, (name, len(own))


async def test_url_parameters_say_what_they_accept(tools: dict[str, Any]) -> None:
    def url(name: str) -> str:
        return str(_props(tools[name])["url"]["description"]).lower()

    for name in ("video_info", "get_transcript"):
        assert "one youtube video" in url(name) and "not a playlist" in url(name)
        assert "id" in url(name)
    for name in ("playlist_info", "transcribe_playlist"):
        assert "playlist" in url(name) and "channel" in url(name)


async def test_limit_states_the_configured_numbers(tools: dict[str, Any]) -> None:
    for name in ("playlist_info", "transcribe_playlist", "start_job"):
        text = _props(tools[name])["limit"]["description"]
        assert "7" in text and "33" in text, name


def test_channel_id_error_gives_the_uploads_playlist() -> None:
    cid = "UC" + "a1B2c3D4e5F6g7H8i9J0kL"
    with pytest.raises(InvalidUrlError) as ei:
        parse_youtube_url(f"https://www.youtube.com/channel/{cid}/videos")
    assert f"https://www.youtube.com/playlist?list=UU{cid[2:]}" in ei.value.message
    # The suggested URL must be accepted by the same parser.
    suggested = re.search(r"https://www\.youtube\.com/playlist\?list=\S+", ei.value.message)
    assert suggested is not None
    assert parse_youtube_url(suggested.group(0)).kind == "playlist"


@pytest.mark.parametrize("path", ["@name/videos", "@name", "c/name", "user/name", "channel/UCabc"])
def test_channel_page_error_says_what_to_use(path: str) -> None:
    with pytest.raises(InvalidUrlError, match="Channel pages are not supported.*playlist"):
        parse_youtube_url(f"https://www.youtube.com/{path}")
