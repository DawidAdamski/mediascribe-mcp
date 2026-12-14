"""Bundled skills (SEP-2640) and their MCP prompt fallbacks."""

import re
from collections.abc import AsyncIterator
from importlib.resources import files
from pathlib import Path
from typing import Any

import pytest
import yaml
from fastmcp import Client
from fastmcp.skills import SkillsClientExtension
from mcp.shared.exceptions import MCPError
from pydantic import BaseModel
from test_server import FakeBackend, FakeYT, make_settings

from mediascribe_mcp import models
from mediascribe_mcp.server import _skill_body, build_server
from mediascribe_mcp.store import TranscriptStore

SKILLS = ("youtube-video", "youtube-playlist-synthesis", "youtube-playlist-per-video")
SKILL_URIS = {f"skill://{name}/SKILL.md" for name in SKILLS}
SKILLS_DIR = Path(str(files("mediascribe_mcp") / "skills"))

# Standalone backticked identifiers that are tool parameters (e.g. "a higher `limit`").
# Arguments inside a call such as `get_transcript(url=..., offset=...)` are checked
# against that tool's own input schema instead (test_call_arguments_exist).
PARAMS = {"limit", "lang", "model", "start"}
CALL_RE = re.compile(r"\b([a-z_]+)\(([^()]*)\)")

# Fields the brief names explicitly, with the model each belongs to.
FIELD_MODELS: dict[str, tuple[type[BaseModel], ...]] = {
    "cached": (models.VideoInfoResult, models.TranscriptPage),
    "has_captions": (models.VideoInfoResult,),
    "needs_whisper": (models.VideoInfoResult,),
    "recommended_mode": (models.VideoInfoResult,),
    "has_more": (models.TranscriptPage,),
    "next_offset": (models.TranscriptPage,),
    "skipped": (models.PlaylistInfoResult, models.PlaylistIndex),
    "next_start": (models.PlaylistInfoResult, models.PlaylistIndex),
    "rejected": (models.PlaylistInfoResult,),
    "error_code": (models.PlaylistItem, models.JobStatusResult),
    "saved": (models.NoteResult,),
    "content": (models.NoteResult,),
    "transcript_uris": (models.NoteResult,),
}


def skill_text(name: str) -> str:
    return (SKILLS_DIR / name / "SKILL.md").read_text(encoding="utf-8")


def all_text() -> str:
    return "\n".join(skill_text(name) for name in SKILLS)


def backtick_spans(text: str) -> list[str]:
    return re.findall(r"`([^`\n]+)`", text)


def model_fields() -> set[str]:
    fields: set[str] = set()
    for obj in vars(models).values():
        if (
            isinstance(obj, type)
            and issubclass(obj, BaseModel)
            and obj.__module__ == models.__name__
        ):
            fields |= set(obj.model_fields)
    return fields


@pytest.fixture
async def client(tmp_path: Path) -> AsyncIterator[Client[Any]]:
    media = tmp_path / "media"
    media.mkdir()
    settings = make_settings(tmp_path, media_dirs=str(media))
    store = TranscriptStore(tmp_path / "cache", max_mb=100, ttl_days=30)
    mcp = build_server(settings, yt=FakeYT(), whisper=FakeBackend(), store=store)  # type: ignore[arg-type]
    async with Client(mcp, extensions=[SkillsClientExtension()]) as c:
        yield c


async def tool_names(client: Client[Any]) -> set[str]:
    return {t.name for t in await client.list_tools()}


async def test_skills_listed(client: Client[Any]) -> None:
    uris = {str(s.uri) for s in await client.list_skills()}
    assert uris >= SKILL_URIS
    resources = {str(r.uri) for r in await client.list_resources()}
    assert resources >= SKILL_URIS


@pytest.mark.parametrize("name", SKILLS)
def test_skill_frontmatter(name: str) -> None:
    text = skill_text(name)
    match = re.match(r"^---\n(.*?)\n---\n", text, re.DOTALL)
    assert match, "SKILL.md must start with YAML frontmatter"
    front = yaml.safe_load(match.group(1))
    assert set(front) == {"name", "description"}
    assert front["name"] == name
    assert 50 <= len(front["description"]) <= 1024
    assert "allowed-tools" not in front and "context" not in front
    assert len(text.splitlines()) < 150


async def test_tool_calls_exist(client: Client[Any]) -> None:
    tools = await tool_names(client)
    called = set(re.findall(r"`([a-z_]+)\(", all_text()))
    assert called, "skills should name the tools they call"
    assert called <= tools, called - tools


def test_no_legacy_names() -> None:
    text = all_text()
    for legacy in (
        "mcp__",
        "save_to_obsidian",
        "transcript_job_start",
        "transcript_job_status",
        "playlist_job_start",
        "playlist_job_status",
        "diagnostics",
        "`transcript(",
    ):
        assert legacy not in text, legacy


async def tool_schemas(client: Client[Any]) -> dict[str, set[str]]:
    return {t.name: set(t.input_schema.get("properties", {})) for t in await client.list_tools()}


async def test_call_arguments_exist(client: Client[Any]) -> None:
    """Each `tool(arg=...)` in the skills uses arguments of THAT tool."""
    schemas = await tool_schemas(client)
    bad: set[str] = set()
    calls = 0
    for span in backtick_spans(all_text()):
        for name, args in CALL_RE.findall(span):
            assert name in schemas, f"unknown tool {name}"
            calls += 1
            bare = re.sub(r"\"[^\"]*\"|'[^']*'", "", args)
            for arg in re.findall(r"\b([a-z_]+)=", bare):
                if arg not in schemas[name]:
                    bad.add(f"{name}({arg}=)")
    assert calls >= 10, "expected the skills to spell out their tool calls"
    assert not bad, f"arguments not in the tool's input schema: {sorted(bad)}"


def test_call_argument_check_catches_wrong_tool() -> None:
    # transcribe_playlist has `limit`, get_transcript does not: a global
    # allowlist would accept both.
    assert CALL_RE.findall("get_transcript(url=..., limit=5)") == [
        ("get_transcript", "url=..., limit=5")
    ]


async def test_fields_exist(client: Client[Any]) -> None:
    """Outside tool calls, every backticked identifier is a tool, a standalone
    parameter from PARAMS or a field of some result model."""
    tools = await tool_names(client)
    fields = model_fields()
    unknown: set[str] = set()
    for span in backtick_spans(all_text()):
        bare = CALL_RE.sub("", span)  # calls are checked per tool above
        bare = re.sub(r"\"[^\"]*\"|'[^']*'", "", bare)  # literals are values, not names
        bare = re.sub(r"skill://\S*|\[[a-z_]+\]", "", bare)  # URIs and error codes
        for ident in re.findall(r"\b[a-z][a-z0-9_]*\b", bare):
            if ident not in tools and ident not in PARAMS and ident not in fields:
                unknown.add(ident)
    assert not unknown, f"not a tool, parameter or result field: {sorted(unknown)}"


def test_named_fields_in_their_models() -> None:
    text = all_text()
    for field, owners in FIELD_MODELS.items():
        if re.search(rf"\b{field}\b", " ".join(backtick_spans(text))):
            assert all(field in m.model_fields for m in owners), field


def test_fields_check_catches_typos() -> None:
    assert "needs_wisper" not in model_fields()
    assert "needs_whisper" in model_fields()


@pytest.mark.parametrize("name", SKILLS)
def test_untrusted_rule(name: str) -> None:
    assert "untrusted" in skill_text(name).lower()


def test_video_skill_rules() -> None:
    text = skill_text("youtube-video")
    for needle in ("`transcribe_file(", "`needs_whisper`", "`cached`", "`has_more`"):
        assert needle in text, needle


@pytest.mark.parametrize(
    ("prompt", "skill"),
    [
        ("youtube_video", "youtube-video"),
        ("youtube_playlist_synthesis", "youtube-playlist-synthesis"),
        ("youtube_playlist_per_video", "youtube-playlist-per-video"),
    ],
)
async def test_prompts_match_skills(client: Client[Any], prompt: str, skill: str) -> None:
    body = _skill_body(skill)
    assert not body.startswith("---") and "description:" not in body.splitlines()[0]
    result = await client.get_prompt(prompt, {"url": "https://youtu.be/x", "request": "tools?"})
    text = result.messages[0].content.text  # type: ignore[union-attr]
    assert body in text
    assert "Input: https://youtu.be/x tools?" in text
    assert not text.endswith("Interactive mode: on")


@pytest.mark.parametrize("value", ["true", "yes", "YES", "1", "on"])
async def test_prompt_interactive(client: Client[Any], value: str) -> None:
    result = await client.get_prompt(
        "youtube_playlist_per_video", {"url": "x", "interactive": value}
    )
    text = result.messages[0].content.text  # type: ignore[union-attr]
    assert text.endswith("\nInteractive mode: on")
    assert _skill_body("youtube-playlist-per-video") in text


@pytest.mark.parametrize("value", ["", "false", "no", "0", " Off "])
async def test_prompt_interactive_off(client: Client[Any], value: str) -> None:
    """MCP prompt arguments are strings; an empty one (as scanners send) means off."""
    result = await client.get_prompt(
        "youtube_playlist_per_video", {"url": "x", "interactive": value}
    )
    text = result.messages[0].content.text  # type: ignore[union-attr]
    assert not text.endswith("Interactive mode: on")


async def test_prompt_interactive_invalid(client: Client[Any]) -> None:
    with pytest.raises(MCPError, match="interactive must be true/false"):
        await client.get_prompt("youtube_playlist_per_video", {"url": "x", "interactive": "maybe"})


async def test_prompt_arguments_are_strings(client: Client[Any]) -> None:
    """Every prompt argument is advertised and accepted as a plain string."""
    for prompt in await client.list_prompts():
        args = {a.name: "" for a in prompt.arguments or []}
        args["url"] = "https://youtu.be/x"
        result = await client.get_prompt(prompt.name, args)
        assert result.messages


async def test_prompts_listed(client: Client[Any]) -> None:
    names = {p.name for p in await client.list_prompts()}
    assert names >= {"youtube_video", "youtube_playlist_synthesis", "youtube_playlist_per_video"}
