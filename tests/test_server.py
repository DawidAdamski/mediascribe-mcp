import asyncio
import json
import threading
import time
from collections.abc import AsyncIterator
from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest
from fastmcp import Client
from fastmcp.exceptions import ToolError
from fastmcp_tasks import call_tool_task
from mcp.shared.exceptions import MCPError
from pydantic import BaseModel

from mediascribe_mcp import models, server
from mediascribe_mcp.captions import Segment
from mediascribe_mcp.config import Settings, load_settings
from mediascribe_mcp.errors import NotAvailableError
from mediascribe_mcp.server import ProgressReporter, build_server, make_progress_bridge
from mediascribe_mcp.store import Transcript, TranscriptStore
from mediascribe_mcp.whisper import WhisperResult
from mediascribe_mcp.youtube import CaptionResult, PlaylistEntry, PlaylistMeta, VideoMeta

VID = "dQw4w9WgXcQ"
URL = f"https://www.youtube.com/watch?v={VID}"
PL_ID = "PL" + "a" * 16
PL_URL = f"https://www.youtube.com/playlist?list={PL_ID}"
TOKEN = "t" * 40
POLL_LIMIT_S = 15.0


def vid(n: int) -> str:
    return f"vid{n:08d}"[:11].ljust(11, "x")


def meta(video_id: str = VID, **kw: Any) -> VideoMeta:
    base: dict[str, Any] = dict(
        video_id=video_id,
        title=f"Title {video_id}",
        channel="Channel",
        published="2024-01-01",
        duration_s=600,
        live_status="not_live",
        original_language="en",
        manual_langs=["en"],
        has_captions=True,
        description="A description",
    )
    base.update(kw)
    return VideoMeta(**base)


class FakeYT:
    def __init__(self) -> None:
        self.metas: dict[str, VideoMeta] = {}
        self.captions: dict[str, str | None] = {}
        self.errors: dict[str, Exception] = {}
        self.meta_error: Exception | None = None
        self.playlist_entries: list[PlaylistEntry] = []
        self.playlist_calls: list[int] = []
        self.playlist_starts: list[int] = []
        self.caption_calls = 0
        self.lock = threading.Lock()

    def video_meta(self, ref: Any) -> tuple[VideoMeta, dict[str, Any]]:
        if self.meta_error is not None:
            raise self.meta_error
        if ref.video_id in self.errors:
            raise self.errors[ref.video_id]
        return self.metas.get(ref.video_id) or meta(ref.video_id), {}

    def fetch_captions(
        self, ref: Any, lang: str, m: VideoMeta, info: dict[str, Any]
    ) -> CaptionResult | None:
        with self.lock:
            self.caption_calls += 1
        text = self.captions.get(ref.video_id, "caption line one\ncaption line two")
        if text is None:
            return None
        segs = [Segment(float(i), line) for i, line in enumerate(text.split("\n"))]
        return CaptionResult(segs, "en", "youtube-captions-manual")

    def playlist(self, ref: Any, limit: int, start: int = 1) -> PlaylistMeta:
        self.playlist_calls.append(limit)
        self.playlist_starts.append(start)
        entries = [
            replace(e, position=i)
            for i, e in enumerate(self.playlist_entries, start=1)
            if start <= i < start + limit
        ]
        left = max(len(self.playlist_entries) - (start - 1) - len(entries), 0)
        return PlaylistMeta(
            playlist_id=ref.playlist_id,
            title="A playlist",
            channel="Channel",
            total=len(self.playlist_entries),
            entries=entries,
            rejected=0,
            skipped=left,
            next_start=start + len(entries) if left and entries else None,
        )

    def download_audio(self, ref: Any, dest_dir: Path, max_duration_s: int) -> Path:
        wav = dest_dir / "audio.wav"
        wav.write_bytes(b"RIFF")
        return wav


class FakeBackend:
    name = "fake"
    model = "tiny"

    def __init__(self) -> None:
        self.threads: list[str] = []
        self.models: list[str | None] = []

    def transcribe(
        self, audio: Path, lang: str, timeout_s: int, model: str | None = None
    ) -> WhisperResult:
        self.threads.append(threading.current_thread().name)
        self.models.append(model)
        return WhisperResult(
            [Segment(0.0, "spoken words")], "en", f"whisper-fake/{model or self.model}"
        )


def make_settings(tmp_path: Path, **env: str) -> Settings:
    base = {"MEDIASCRIBE_CACHE_DIR": str(tmp_path / "cache"), "MEDIASCRIBE_WHISPER_BACKEND": "off"}
    base.update({f"MEDIASCRIBE_{k.upper()}": v for k, v in env.items()})
    return load_settings(env=base)


@pytest.fixture
def yt() -> FakeYT:
    return FakeYT()


@pytest.fixture
def backend() -> FakeBackend:
    return FakeBackend()


@pytest.fixture
def store(tmp_path: Path) -> TranscriptStore:
    return TranscriptStore(tmp_path / "cache", max_mb=100, ttl_days=30)


def make(
    tmp_path: Path,
    yt: FakeYT,
    backend: FakeBackend | None,
    store: TranscriptStore,
    **env: str,
) -> Any:
    return build_server(make_settings(tmp_path, **env), yt=yt, whisper=backend, store=store)  # type: ignore[arg-type]


@pytest.fixture
async def client(
    tmp_path: Path, yt: FakeYT, backend: FakeBackend, store: TranscriptStore
) -> AsyncIterator[Client[Any]]:
    async with Client(make(tmp_path, yt, backend, store)) as c:
        yield c


def put(store: TranscriptStore, video_id: str = VID, text: str = "cached words") -> None:
    store.put(
        Transcript(
            video_id=video_id,
            url=f"https://www.youtube.com/watch?v={video_id}",
            title="Cached title",
            channel="Channel",
            published=None,
            duration_s=60,
            language="en",
            source="youtube-captions-manual",
            plain_text=text,
            timed_text=f"[0:00] {text}",
            created="2024-01-01T00:00:00+00:00",
        )
    )


async def poll(c: Client[Any], job_id: str, **args: Any) -> dict[str, Any]:
    deadline = time.monotonic() + POLL_LIMIT_S
    while time.monotonic() < deadline:
        data = (await c.call_tool("job_status", {"job_id": job_id, **args})).structured_content
        assert data is not None
        if data["status"] != "running":
            return data
        await asyncio.sleep(0.05)
    raise AssertionError("job did not finish in time")


BASE_TOOLS = {
    "video_info",
    "get_transcript",
    "playlist_info",
    "transcribe_playlist",
    "start_job",
    "job_status",
    "export_note",
    "server_status",
}


async def test_tools_listed_stdio(
    tmp_path: Path, yt: FakeYT, backend: FakeBackend, store: TranscriptStore
) -> None:
    async with Client(make(tmp_path, yt, backend, store)) as c:
        assert {t.name for t in await c.list_tools()} == BASE_TOOLS
    media = tmp_path / "media"
    media.mkdir()
    async with Client(make(tmp_path, yt, backend, store, media_dirs=str(media))) as c:
        assert {t.name for t in await c.list_tools()} == BASE_TOOLS | {"transcribe_file"}


async def test_transcribe_file_absent_over_http(
    tmp_path: Path, yt: FakeYT, backend: FakeBackend, store: TranscriptStore
) -> None:
    media = tmp_path / "media"
    media.mkdir()
    mcp = make(
        tmp_path, yt, backend, store, transport="http", auth_token=TOKEN, media_dirs=str(media)
    )
    names = {t.name for t in await mcp.list_tools()}
    assert names == BASE_TOOLS


async def test_annotations_for_all_tools(client: Client[Any]) -> None:
    writes = {"get_transcript", "transcribe_playlist", "start_job", "export_note"}
    network = {"video_info", "get_transcript", "playlist_info", "transcribe_playlist", "start_job"}
    for t in await client.list_tools():
        a = t.annotations
        assert a is not None, t.name
        assert a.destructive_hint is False, t.name
        assert a.read_only_hint is (t.name not in writes), t.name
        assert a.open_world_hint is (t.name in network), t.name
        assert a.idempotent_hint is not None, t.name


async def test_untrusted_sentence_in_content_tools(client: Client[Any]) -> None:
    content_tools = BASE_TOOLS - {"start_job", "server_status"}
    for t in await client.list_tools():
        if t.name in content_tools:
            assert (t.description or "").endswith(server.UNTRUSTED_NOTE), t.name


async def test_video_info_fields(client: Client[Any], yt: FakeYT) -> None:
    data = (await client.call_tool("video_info", {"url": URL})).structured_content
    assert data is not None
    assert data["recommended_mode"] == "captions"
    assert data["needs_whisper"] is False
    assert data["cached"] is False
    assert data["content_origin"] == "untrusted_external"
    assert data["duration"] == "10:00"
    yt.metas[VID] = meta(live_status="is_live")
    data = (await client.call_tool("video_info", {"url": URL})).structured_content
    assert data is not None
    assert data["recommended_mode"] == "unavailable" and data["live"] is True


async def test_video_info_without_captions_and_backend(
    tmp_path: Path, yt: FakeYT, store: TranscriptStore
) -> None:
    yt.metas[VID] = meta(has_captions=False, manual_langs=[])
    async with Client(make(tmp_path, yt, None, store)) as c:
        data = (await c.call_tool("video_info", {"url": URL})).structured_content
    assert data is not None
    assert data["needs_whisper"] is True and data["recommended_mode"] == "unavailable"


async def test_get_transcript_pagination(client: Client[Any], yt: FakeYT) -> None:
    lines = [f"line {i:05d} " + "x" * 80 for i in range(1000)]
    yt.captions[VID] = "\n".join(lines)
    first = (await client.call_tool("get_transcript", {"url": URL})).structured_content
    assert first is not None
    assert first["has_more"] is True and first["cached"] is False
    assert first["content_origin"] == "untrusted_external"
    second = (
        await client.call_tool("get_transcript", {"url": URL, "offset": first["next_offset"]})
    ).structured_content
    assert second is not None
    assert second["cached"] is True
    text = first["transcript"] + second["transcript"]
    while second["has_more"]:
        second = (
            await client.call_tool("get_transcript", {"url": URL, "offset": second["next_offset"]})
        ).structured_content
        assert second is not None
        text += second["transcript"]
    assert text == "\n".join(lines)
    assert second["next_offset"] is None
    assert yt.caption_calls == 1


async def test_input_validation(client: Client[Any]) -> None:
    for name, args in [
        ("get_transcript", {"url": URL, "offset": -1}),
        ("playlist_info", {"url": PL_URL, "limit": -5}),
        ("get_transcript", {"url": URL, "lang": "pl; rm"}),
        ("get_transcript", {"url": "x" * 3000}),
        ("job_status", {"job_id": "j" * 65}),
    ]:
        with pytest.raises(ToolError):
            await client.call_tool(name, args)
    data = (await client.call_tool("get_transcript", {"url": URL, "lang": "PL"})).structured_content
    assert data is not None and data["transcript"]


async def test_lang_is_lowercased(client: Client[Any], yt: FakeYT) -> None:
    seen: list[str] = []
    original = yt.fetch_captions

    def spy(ref: Any, lang: str, m: VideoMeta, info: dict[str, Any]) -> CaptionResult | None:
        seen.append(lang)
        return original(ref, lang, m, info)

    yt.fetch_captions = spy  # type: ignore[method-assign]
    await client.call_tool("get_transcript", {"url": URL, "lang": "PT-BR"})
    assert seen == ["pt-br"]


async def test_error_code_on_wire(client: Client[Any]) -> None:
    with pytest.raises(ToolError) as exc:
        await client.call_tool("get_transcript", {"url": "https://evil.com"})
    assert str(exc.value).startswith("[invalid_url]")
    with pytest.raises(ToolError) as exc:
        await client.call_tool("video_info", {"url": "https://evil.com"})
    assert str(exc.value).startswith("[invalid_url]")


def _no_leak(text: str) -> None:
    assert "/home/x" not in text
    assert "Traceback" not in text


async def test_masking_everywhere(
    tmp_path: Path,
    yt: FakeYT,
    backend: FakeBackend,
    store: TranscriptStore,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    yt.meta_error = RuntimeError("/home/x")
    async with Client(make(tmp_path, yt, backend, store)) as c:
        # Foreground call (the client drives tasks transparently).
        r = await c.call_tool("get_transcript", {"url": URL}, raise_on_error=False)
        assert r.is_error
        text = json.dumps([b.model_dump() for b in r.content])
        _no_leak(text)
        assert "[internal]" in text

        # Explicitly through the Tasks extension.
        task = await call_tool_task(c, "get_transcript", {"url": URL}, raise_on_error=False)
        tr = await task.result()
        assert tr.is_error
        _no_leak(json.dumps([b.model_dump() for b in tr.content]))

        # Sync tool.
        r = await c.call_tool("video_info", {"url": URL}, raise_on_error=False)
        assert r.is_error
        _no_leak(json.dumps([b.model_dump() for b in r.content]))

        # Resource with a broken store.
        def broken(video_id: str) -> None:
            raise RuntimeError("/home/x")

        store.best = broken  # type: ignore[method-assign,assignment]
        with pytest.raises(Exception) as exc:
            await c.read_resource(f"transcript://{VID}.md")
        _no_leak(str(exc.value))

        # Prompt with a bad argument: a real validation failure, not "unknown prompt".
        with pytest.raises(Exception) as exc:
            await c.get_prompt("youtube_playlist_per_video", {"url": "x", "interactive": "maybe"})
        _no_leak(str(exc.value))
        assert "interactive" in str(exc.value)
        assert "unknown prompt" not in str(exc.value).lower()

        # Prompt whose rendering fails inside the server.
        def broken_body(name: str) -> str:
            raise RuntimeError("/home/x")

        monkeypatch.setattr(server, "_skill_body", broken_body)
        with pytest.raises(Exception) as exc:
            await c.get_prompt("youtube_video", {"url": URL})
        _no_leak(str(exc.value))
        assert "unknown prompt" not in str(exc.value).lower()

        # A start_job job that ended in an internal error.
        started = (await c.call_tool("start_job", {"kind": "transcript", "url": URL})).data
        data = await poll(c, started.job_id)
        assert data["status"] == "error" and data["error_code"] == "internal"
        _no_leak(json.dumps(data))


async def test_playlist_default_captions_only(
    client: Client[Any], yt: FakeYT, backend: FakeBackend
) -> None:
    yt.playlist_entries = [PlaylistEntry(vid(i), f"T{i}", 600) for i in range(3)]
    yt.captions[vid(1)] = None
    data = (await client.call_tool("transcribe_playlist", {"url": PL_URL})).structured_content
    assert data is not None
    assert [i["status"] for i in data["items"]] == ["done", "error", "done"]
    assert data["items"][1]["error_code"] == "not_available"
    assert backend.threads == []
    assert data["content_origin"] == "untrusted_external"
    assert "transcript" not in json.dumps(data["items"][0])


async def test_playlist_whisper_budget(
    client: Client[Any], yt: FakeYT, backend: FakeBackend
) -> None:
    yt.playlist_entries = [PlaylistEntry(vid(i), f"T{i}", 20 * 60) for i in range(30)]
    with pytest.raises(ToolError) as exc:
        await client.call_tool("transcribe_playlist", {"url": PL_URL, "mode": "auto", "limit": 30})
    msg = str(exc.value)
    assert msg.startswith("[limit_exceeded]")
    assert "600" in msg and "300" in msg
    with pytest.raises(ToolError) as exc:
        await client.call_tool(
            "start_job", {"kind": "playlist", "url": PL_URL, "mode": "whisper", "limit": 30}
        )
    assert str(exc.value).startswith("[limit_exceeded]")
    assert backend.threads == []


async def test_playlist_unknown_duration_counts_as_max(client: Client[Any], yt: FakeYT) -> None:
    yt.playlist_entries = [PlaylistEntry(vid(i), None, None) for i in range(2)]
    with pytest.raises(ToolError) as exc:
        await client.call_tool("transcribe_playlist", {"url": PL_URL, "mode": "auto"})
    assert "480" in str(exc.value)


async def test_playlist_continues_on_error(client: Client[Any], yt: FakeYT) -> None:
    yt.playlist_entries = [PlaylistEntry(vid(i), f"T{i}", 600) for i in range(3)]
    yt.errors[vid(1)] = NotAvailableError("Video unavailable")
    data = (await client.call_tool("transcribe_playlist", {"url": PL_URL})).structured_content
    assert data is not None
    assert [i["status"] for i in data["items"]] == ["done", "error", "done"]
    assert data["items"][1]["error_code"] == "not_available"
    assert data["done"] == 2 and data["errors"] == 1


async def test_playlist_internal_error_is_masked(client: Client[Any], yt: FakeYT) -> None:
    yt.playlist_entries = [PlaylistEntry(vid(0), "T", 600)]
    yt.errors[vid(0)] = RuntimeError("/home/x")
    data = (await client.call_tool("transcribe_playlist", {"url": PL_URL})).structured_content
    assert data is not None
    assert data["items"][0]["error_code"] == "internal"
    _no_leak(json.dumps(data))


async def test_playlist_limit_capped(client: Client[Any], yt: FakeYT) -> None:
    yt.playlist_entries = [PlaylistEntry(vid(i), f"T{i}", 60) for i in range(150)]
    data = (
        await client.call_tool("playlist_info", {"url": PL_URL, "limit": 1000})
    ).structured_content
    assert data is not None
    assert yt.playlist_calls == [100]
    assert data["returned"] == 100 and data["skipped"] == 50
    assert data["note"] and "50" in data["note"]
    await client.call_tool("playlist_info", {"url": PL_URL})
    assert yt.playlist_calls[-1] == 25


async def test_bare_video_id_is_accepted(client: Client[Any]) -> None:
    data = (await client.call_tool("video_info", {"url": VID})).structured_content
    assert data is not None and data["video_id"] == VID
    data = (await client.call_tool("get_transcript", {"url": f" {VID} "})).structured_content
    assert data is not None and data["video_id"] == VID
    started = (await client.call_tool("start_job", {"kind": "transcript", "url": VID})).data
    assert (await poll(client, started.job_id))["status"] == "done"
    with pytest.raises(ToolError, match="invalid_url"):
        await client.call_tool("playlist_info", {"url": VID})


async def test_playlist_index_reports_videos_left_out(client: Client[Any], yt: FakeYT) -> None:
    yt.playlist_entries = [PlaylistEntry(vid(i), f"T{i}", 60) for i in range(60)]
    data = (await client.call_tool("transcribe_playlist", {"url": PL_URL})).structured_content
    assert data is not None
    assert len(data["items"]) == 25 and data["total"] == 60 and data["skipped"] == 35
    assert "35 more videos" in data["note"] and "up to 100" in data["note"]

    args = {"kind": "playlist", "url": PL_URL, "limit": 50}
    started = (await client.call_tool("start_job", args)).data
    index = (await poll(client, started.job_id))["playlist"]
    assert index["skipped"] == 10 and "limit 50" in index["note"]

    data = (
        await client.call_tool("transcribe_playlist", {"url": PL_URL, "limit": 60})
    ).structured_content
    assert data is not None
    assert data["skipped"] == 0 and data["note"] is None


async def test_playlist_pages_cover_everything_once(client: Client[Any], yt: FakeYT) -> None:
    yt.playlist_entries = [PlaylistEntry(vid(i), f"T{i}", 60) for i in range(250)]
    seen: list[tuple[int, str]] = []
    start: int | None = 1
    while start is not None:
        data = (
            await client.call_tool("playlist_info", {"url": PL_URL, "limit": 100, "start": start})
        ).structured_content
        assert data is not None
        seen += [(v["index"], v["video_id"]) for v in data["videos"]]
        start = data["next_start"]
    assert yt.playlist_starts == [1, 101, 201]
    assert seen == [(i + 1, vid(i)) for i in range(250)]
    assert data["skipped"] == 0 and data["note"] is None


async def test_transcribe_playlist_next_page(client: Client[Any], yt: FakeYT) -> None:
    yt.playlist_entries = [PlaylistEntry(vid(i), f"T{i}", 60) for i in range(10)]
    args = {"url": PL_URL, "limit": 4, "start": 5}
    data = (await client.call_tool("transcribe_playlist", args)).structured_content
    assert data is not None
    assert [i["index"] for i in data["items"]] == [5, 6, 7, 8]
    assert data["done"] == 4 and data["skipped"] == 2 and data["next_start"] == 9
    assert "start=9" in data["note"]

    started = (
        await client.call_tool(
            "start_job", {"kind": "playlist", "url": PL_URL, "limit": 4, "start": 9}
        )
    ).data
    index = (await poll(client, started.job_id))["playlist"]
    assert [i["index"] for i in index["items"]] == [9, 10]
    assert index["next_start"] is None and index["note"] is None


async def test_playlist_start_past_the_end(client: Client[Any], yt: FakeYT) -> None:
    yt.playlist_entries = [PlaylistEntry(vid(0), "T", 60)]
    data = (await client.call_tool("playlist_info", {"url": PL_URL, "start": 7})).structured_content
    assert data is not None
    assert data["videos"] == [] and data["next_start"] is None
    assert "position 7" in data["note"]


@pytest.mark.parametrize("start", [0, -1, 20_001])
async def test_playlist_start_bounds(client: Client[Any], yt: FakeYT, start: int) -> None:
    with pytest.raises(ToolError):
        await client.call_tool("playlist_info", {"url": PL_URL, "start": start})
    assert yt.playlist_calls == []


async def test_playlist_note_at_the_maximum(client: Client[Any], yt: FakeYT) -> None:
    yt.playlist_entries = [PlaylistEntry(vid(i), f"T{i}", 60) for i in range(150)]
    data = (
        await client.call_tool("playlist_info", {"url": PL_URL, "limit": 1000})
    ).structured_content
    assert data is not None
    assert "start=101" in data["note"] and "higher limit" not in data["note"]


async def test_playlist_info_from_watch_url_with_list(client: Client[Any], yt: FakeYT) -> None:
    yt.playlist_entries = [PlaylistEntry(vid(0), "T", 61)]
    data = (
        await client.call_tool("playlist_info", {"url": f"{URL}&list={PL_ID}"})
    ).structured_content
    assert data is not None
    assert data["playlist_id"] == PL_ID and data["total_duration"] == "1:01"


async def test_start_job_playlist_completes_with_one_worker(
    tmp_path: Path, yt: FakeYT, backend: FakeBackend, store: TranscriptStore
) -> None:
    yt.playlist_entries = [PlaylistEntry(vid(i), f"T{i}", 12 * 60) for i in range(25)]
    for i in range(25):
        yt.metas[vid(i)] = meta(vid(i), duration_s=12 * 60, has_captions=False)
    mcp = make(tmp_path, yt, backend, store, max_concurrent_jobs="1")
    async with Client(mcp) as c:
        started = (
            await c.call_tool("start_job", {"kind": "playlist", "url": PL_URL, "mode": "whisper"})
        ).structured_content
        assert started is not None and started["status"] == "running"
        t0 = time.monotonic()
        data = await poll(c, started["job_id"])
        assert time.monotonic() - t0 < POLL_LIMIT_S
    assert data["status"] == "done", data
    assert data["playlist"]["done"] == 25
    # Every leaf went through the single-worker pool (EGM B1: no coordinator deadlock).
    assert len(backend.threads) == 25
    assert all(name.startswith("mediascribe-leaf") for name in backend.threads)
    assert yt.caption_calls == 0


async def test_start_job_transcript(client: Client[Any]) -> None:
    started = (await client.call_tool("start_job", {"kind": "transcript", "url": URL})).data
    data = await poll(client, started.job_id, timestamps=True)
    assert data["status"] == "done"
    assert data["transcript"]["transcript"].startswith("[0:00] caption line one")
    assert data["content_origin"] == "untrusted_external"


async def test_job_status_unknown_hint(client: Client[Any]) -> None:
    data = (await client.call_tool("job_status", {"job_id": "nope"})).structured_content
    assert data is not None
    assert data["status"] == "unknown"
    assert data["hint"] == (
        "Job not found (the server may have restarted). "
        "Start it again; finished transcripts are cached."
    )


async def test_export_note_without_notes_dir(client: Client[Any], store: TranscriptStore) -> None:
    put(store)
    data = (
        await client.call_tool("export_note", {"urls": [URL], "summary": "My summary"})
    ).structured_content
    assert data is not None
    assert data["saved"] is False
    assert "## Transcript" not in data["content"]
    assert "My summary" in data["content"]
    assert data["transcript_uris"] == [f"transcript://{VID}.md"]
    assert data["content_origin"] == "untrusted_external"
    contents = await client.read_resource(data["transcript_uris"][0])
    assert "cached words" in contents[0].text  # type: ignore[union-attr]


async def test_export_note_accepts_bare_id(client: Client[Any], store: TranscriptStore) -> None:
    put(store)
    data = (await client.call_tool("export_note", {"urls": [VID]})).structured_content
    assert data is not None and data["transcript_uris"] == [f"transcript://{VID}.md"]


async def test_export_note_uses_requested_lang(
    tmp_path: Path, yt: FakeYT, backend: FakeBackend, store: TranscriptStore
) -> None:
    put(store, text="english words")
    store.put(
        Transcript(
            video_id=VID,
            url=URL,
            title="Tytuł",
            channel="Channel",
            published=None,
            duration_s=60,
            language="pl",
            source="youtube-captions-auto",
            plain_text="polskie słowa",
            timed_text="[0:00] polskie słowa",
            created="2024-01-01T00:00:00+00:00",
        )
    )
    notes = tmp_path / "notes"
    notes.mkdir()
    async with Client(make(tmp_path, yt, backend, store, notes_dir=str(notes))) as c:
        data = (await c.call_tool("export_note", {"urls": [URL], "lang": "pl"})).structured_content
        assert data is not None
        assert "polskie słowa" in Path(data["path"]).read_text(encoding="utf-8")
        with pytest.raises(ToolError, match="lang=de"):
            await c.call_tool("export_note", {"urls": [URL], "lang": "de"})


async def test_export_note_with_notes_dir(
    tmp_path: Path, yt: FakeYT, backend: FakeBackend, store: TranscriptStore
) -> None:
    notes = tmp_path / "notes"
    notes.mkdir()
    put(store)
    async with Client(make(tmp_path, yt, backend, store, notes_dir=str(notes))) as c:
        data = (await c.call_tool("export_note", {"urls": [URL]})).structured_content
    assert data is not None
    assert data["saved"] is True and data["preview"]
    assert len(data["preview"]) <= 500
    assert Path(data["path"]).is_file()
    assert "## Transcript" in Path(data["path"]).read_text(encoding="utf-8")


async def test_export_note_http_path_is_relative(
    tmp_path: Path, yt: FakeYT, backend: FakeBackend, store: TranscriptStore
) -> None:
    notes = tmp_path / "notes"
    notes.mkdir()
    put(store)
    mcp = make(
        tmp_path, yt, backend, store, notes_dir=str(notes), transport="http", auth_token=TOKEN
    )
    async with Client(mcp) as c:
        data = (await c.call_tool("export_note", {"urls": [URL]})).structured_content
    assert data is not None
    assert str(tmp_path) not in json.dumps(data)
    assert (notes / data["path"]).is_file()


async def test_export_note_requires_cache(client: Client[Any]) -> None:
    with pytest.raises(ToolError) as exc:
        await client.call_tool("export_note", {"urls": [URL]})
    assert str(exc.value).startswith("[not_cached]")


async def test_export_note_limits(client: Client[Any], store: TranscriptStore) -> None:
    put(store)
    for args in [
        {"urls": [URL], "tags": [f"t{i}" for i in range(21)]},
        {"urls": [URL], "tags": ["a b"]},
        {"urls": [URL], "summary": "s" * 100_001},
        {"urls": [URL], "title": "t" * 201},
        {"urls": []},
        {"urls": [URL] * 101},
    ]:
        with pytest.raises(ToolError):
            await client.call_tool("export_note", args)


async def test_resource_rejects_bad_id(client: Client[Any], store: TranscriptStore) -> None:
    for uri in ["transcript://..%2Fx.md", "transcript://short.md"]:
        with pytest.raises(Exception) as exc:
            await client.read_resource(uri)
        assert "Traceback" not in str(exc.value)
    with pytest.raises(Exception) as exc:
        await client.read_resource(f"transcript://{VID}.md")
    assert "[not_cached]" in str(exc.value)


async def test_resource_not_found_is_invalid_params(client: Client[Any]) -> None:
    """SEP-2164 (2026-07-28): a resource that does not exist is -32602, not -32002/-32603;
    the message keeps the hint for the model and data names the URI."""
    with pytest.raises(MCPError) as exc:
        await client.read_resource(f"transcript://{VID}.md")
    assert exc.value.code == -32602
    assert exc.value.message.startswith("[not_cached] Fetch the transcript first")
    assert exc.value.data == {"uri": f"transcript://{VID}.md"}
    with pytest.raises(MCPError) as exc:
        await client.read_resource("transcript://short.md")
    assert exc.value.code == -32602
    assert exc.value.data == {"uri": "transcript://short.md"}


async def test_cache_hints(client: Client[Any], store: TranscriptStore) -> None:
    """SEP-2549: the lists are fixed while the server runs, so clients may keep them for
    ten minutes; a transcript read is not cached (the best transcript can change)."""
    for result in [
        await client.list_tools_mcp(),
        await client.list_prompts_mcp(),
        await client.list_resource_templates_mcp(),
    ]:
        assert (result.ttl_ms, result.cache_scope) == (600_000, "private")
    put(store)
    read = await client.read_resource_mcp(f"transcript://{VID}.md")
    assert (read.ttl_ms, read.cache_scope) == (0, "private")
    assert read.contents[0].mime_type == "text/markdown"


async def test_resource_is_neutralized(client: Client[Any], store: TranscriptStore) -> None:
    put(store, text="```dataviewjs\nalert(1)\n```")
    contents = await client.read_resource(f"transcript://{VID}.md")
    assert "```" not in contents[0].text  # type: ignore[union-attr]


async def test_status_http_hides_paths(
    tmp_path: Path, yt: FakeYT, backend: FakeBackend, store: TranscriptStore
) -> None:
    notes = tmp_path / "notes"
    notes.mkdir()
    mcp = make(
        tmp_path, yt, backend, store, notes_dir=str(notes), transport="http", auth_token=TOKEN
    )
    async with Client(mcp) as c:
        data = (await c.call_tool("server_status")).structured_content
    assert data is not None
    raw = json.dumps(data)
    assert str(tmp_path) not in raw
    assert data["cache_dir"] is None and data["notes_dir"] is None
    assert data["media_dirs"] == []
    assert "ffmpeg" in data and data["yt_dlp_version"]
    assert data["notes_enabled"] is True and data["whisper_backend"] == "fake"
    assert TOKEN not in raw


async def test_status_stdio_shows_paths(tmp_path: Path, yt: FakeYT, store: TranscriptStore) -> None:
    async with Client(make(tmp_path, yt, None, store)) as c:
        data = (await c.call_tool("server_status")).structured_content
    assert data is not None
    assert data["cache_dir"] == str(tmp_path / "cache")
    assert data["media_dirs"] == []
    assert data["whisper_backend"] is None
    assert "cannot be transcribed" in data["whisper_warning"]


async def test_status_stdio_lists_media_dirs(
    tmp_path: Path, yt: FakeYT, store: TranscriptStore
) -> None:
    """The model learns where transcribe_file may read from, instead of guessing paths."""
    media = [tmp_path / "audio", tmp_path / "video"]
    for d in media:
        d.mkdir()
    dirs = ":".join(str(d) for d in media)
    async with Client(make(tmp_path, yt, None, store, media_dirs=dirs)) as c:
        data = (await c.call_tool("server_status")).structured_content
        tools = {t.name: t for t in await c.list_tools()}
    assert data is not None
    assert data["media_dirs"] == [str(d) for d in media]
    assert "server_status" in (tools["transcribe_file"].description or "")


async def test_status_http_hides_media_dirs(
    tmp_path: Path, yt: FakeYT, backend: FakeBackend, store: TranscriptStore
) -> None:
    media = tmp_path / "media"
    media.mkdir()
    mcp = make(
        tmp_path, yt, backend, store, media_dirs=str(media), transport="http", auth_token=TOKEN
    )
    async with Client(mcp) as c:
        data = (await c.call_tool("server_status")).structured_content
    assert data is not None
    assert data["media_dirs"] == []
    assert str(media) not in json.dumps(data)


async def test_progress_bridge() -> None:
    class FakeProgress:
        def __init__(self) -> None:
            self.messages: list[str | None] = []
            self.event = asyncio.Event()

        async def set_message(self, message: str | None) -> None:
            self.messages.append(message)
            self.event.set()

    progress = FakeProgress()
    bridge = make_progress_bridge(ProgressReporter(progress, None))  # type: ignore[arg-type]
    t = threading.Thread(target=bridge, args=("downloading audio",))
    t.start()
    t.join()
    await asyncio.wait_for(progress.event.wait(), 5)
    assert progress.messages == ["downloading audio"]


class PlainClient(Client[Any]):
    """A client without the Tasks extension (like Claude Code): tools run in the foreground."""

    _auto_internal_extensions = False


async def test_foreground_progress_notifications(
    tmp_path: Path, yt: FakeYT, backend: FakeBackend, store: TranscriptStore
) -> None:
    yt.metas[VID] = meta(has_captions=False)
    yt.captions[VID] = None
    got: list[tuple[float, float | None, str | None]] = []

    async def handler(progress: float, total: float | None, message: str | None) -> None:
        got.append((progress, total, message))

    async with PlainClient(make(tmp_path, yt, backend, store), progress_handler=handler) as c:
        await c.call_tool("get_transcript", {"url": URL})
    assert [m for _, _, m in got] == ["captions", "downloading audio", "transcribing"]
    assert [p for p, _, _ in got] == [1, 2, 3]
    assert all(t is None for _, t, _ in got)


async def test_foreground_playlist_progress_counts_videos(
    tmp_path: Path, yt: FakeYT, backend: FakeBackend, store: TranscriptStore
) -> None:
    yt.playlist_entries = [PlaylistEntry(vid(i), f"T{i}", 600) for i in range(3)]
    got: list[tuple[float, float | None, str | None]] = []

    async def handler(progress: float, total: float | None, message: str | None) -> None:
        got.append((progress, total, message))

    async with PlainClient(make(tmp_path, yt, backend, store), progress_handler=handler) as c:
        await c.call_tool("transcribe_playlist", {"url": PL_URL})
    assert got == [(n, 3, f"{n + 1}/3: {vid(n)}") for n in range(3)]


async def test_failed_progress_notification_does_not_fail_the_call() -> None:
    class FakeProgress:
        async def set_message(self, message: str | None) -> None:
            pass

    class BrokenCtx:
        is_background_task = False

        async def report_progress(self, *args: Any) -> None:
            raise ConnectionError("client gone")

    reporter = ProgressReporter(FakeProgress(), BrokenCtx())  # type: ignore[arg-type]
    await reporter.report("1/2: x", 0, 2)  # no exception


async def test_whisper_runs_through_pool_from_task(
    tmp_path: Path, yt: FakeYT, backend: FakeBackend, store: TranscriptStore
) -> None:
    yt.metas[VID] = meta(has_captions=False)
    yt.captions[VID] = None
    async with Client(make(tmp_path, yt, backend, store)) as c:
        data = (await c.call_tool("get_transcript", {"url": URL})).structured_content
    assert data is not None
    assert data["source"] == "whisper-fake/tiny"
    assert backend.threads and backend.threads[0].startswith("mediascribe-leaf")


async def test_shutdown_after_lifespan(
    tmp_path: Path, yt: FakeYT, backend: FakeBackend, store: TranscriptStore
) -> None:
    yt.metas[VID] = meta(has_captions=False)
    yt.captions[VID] = None
    mcp = make(tmp_path, yt, backend, store)
    async with Client(mcp):
        pass
    async with Client(mcp) as c:  # queue was shut down with the first lifespan
        r = await c.call_tool("get_transcript", {"url": URL}, raise_on_error=False)
    text = json.dumps([b.model_dump() for b in r.content])
    assert r.is_error and "[busy]" in text


MODELS_WITHOUT_YOUTUBE_TEXT = {"JobStarted", "StatusResult"}
NESTED_MODELS = {"PlaylistVideo", "PlaylistItem"}  # only inside models that carry the marker


def _result_models() -> list[type[BaseModel]]:
    out = []
    for name in dir(models):
        obj = getattr(models, name)
        if (
            isinstance(obj, type)
            and issubclass(obj, BaseModel)
            and obj.__module__ == models.__name__
            and not name.startswith("_")
            and name not in MODELS_WITHOUT_YOUTUBE_TEXT | NESTED_MODELS
        ):
            out.append(obj)
    return out


@pytest.mark.parametrize("model", _result_models(), ids=lambda m: m.__name__)
def test_models_mark_untrusted_content(model: type[BaseModel]) -> None:
    field = model.model_fields["content_origin"]
    assert field.default == "untrusted_external"


def test_result_models_cover_expected() -> None:
    names = {m.__name__ for m in _result_models()}
    assert names == {
        "VideoInfoResult",
        "TranscriptPage",
        "PlaylistInfoResult",
        "PlaylistIndex",
        "JobStatusResult",
        "NoteResult",
    }


def test_models_forbid_extra() -> None:
    with pytest.raises(ValueError):
        models.JobStarted(job_id="x", hint="h", extra="nope")  # type: ignore[call-arg]


def test_only_mcp_layer_imports_fastmcp() -> None:
    allowed = {"server.py", "auth.py", "http_guard.py"}
    pkg = Path(server.__file__).parent
    banned = ("fastmcp", "starlette", "uvicorn", "mcp", "mcp_types", "fastmcp_tasks")
    offenders = []
    for path in pkg.rglob("*.py"):
        if path.name in allowed:
            continue
        for line in path.read_text(encoding="utf-8").splitlines():
            stripped = line.strip()
            for mod in banned:
                if stripped.startswith((f"import {mod}", f"from {mod} ", f"from {mod}.")):
                    offenders.append(f"{path.name}: {stripped}")
    assert offenders == []


async def test_start_job_playlist_busy_before_fetch(
    tmp_path: Path, yt: FakeYT, backend: FakeBackend, store: TranscriptStore
) -> None:
    yt.playlist_entries = [PlaylistEntry(vid(0), "T", 60)]
    gate = threading.Event()
    original = yt.fetch_captions

    def slow(ref: Any, lang: str, m: VideoMeta, info: dict[str, Any]) -> CaptionResult | None:
        gate.wait(5)
        return original(ref, lang, m, info)

    yt.fetch_captions = slow  # type: ignore[method-assign]
    async with Client(make(tmp_path, yt, backend, store, max_active_jobs="1")) as c:
        await c.call_tool("start_job", {"kind": "transcript", "url": URL})
        with pytest.raises(ToolError) as exc:
            await c.call_tool("start_job", {"kind": "playlist", "url": PL_URL})
        assert str(exc.value).startswith("[busy]")
        assert yt.playlist_calls == []  # refused before touching the network
        gate.set()


async def test_playlist_task_shares_job_cap(
    tmp_path: Path, yt: FakeYT, backend: FakeBackend, store: TranscriptStore
) -> None:
    yt.playlist_entries = [PlaylistEntry(vid(0), "T", 60)]
    gate = threading.Event()
    original = yt.fetch_captions

    def slow(ref: Any, lang: str, m: VideoMeta, info: dict[str, Any]) -> CaptionResult | None:
        gate.wait(5)
        return original(ref, lang, m, info)

    yt.fetch_captions = slow  # type: ignore[method-assign]
    async with Client(make(tmp_path, yt, backend, store, max_active_jobs="1")) as c:
        await c.call_tool("start_job", {"kind": "transcript", "url": URL})
        with pytest.raises(ToolError) as exc:
            await c.call_tool("transcribe_playlist", {"url": PL_URL})
        assert str(exc.value).startswith("[busy]")
        gate.set()


def test_uvicorn_limit_concurrency(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    seen: dict[str, Any] = {}
    monkeypatch.setattr(server.uvicorn, "run", lambda app, **kw: seen.update(kw))
    settings = make_settings(tmp_path, transport="http", auth_token=TOKEN, max_active_jobs="3")
    server.run(build_server(settings, yt=FakeYT(), whisper=None), settings)  # type: ignore[arg-type]
    assert seen["limit_concurrency"] == server.http_concurrency_limit(settings) == 16
    big = make_settings(tmp_path, transport="http", auth_token=TOKEN, max_active_jobs="10")
    assert server.http_concurrency_limit(big) == 40


# --- per-request Whisper model ------------------------------------------------

WHISPER_TOOLS = {"get_transcript", "transcribe_playlist", "start_job", "transcribe_file"}


async def test_model_argument_on_whisper_tools(
    tmp_path: Path, yt: FakeYT, store: TranscriptStore
) -> None:
    media = tmp_path / "media"
    media.mkdir()
    mcp = make(tmp_path, yt, FakeBackend(), store, media_dirs=str(media))
    async with Client(mcp) as c:
        schemas = {t.name: t.input_schema.get("properties", {}) for t in await c.list_tools()}
    for name, props in schemas.items():
        assert ("model" in props) == (name in WHISPER_TOOLS), name


async def test_model_on_the_wire(
    tmp_path: Path, yt: FakeYT, backend: FakeBackend, store: TranscriptStore
) -> None:
    yt.captions[VID] = None
    mcp = make(tmp_path, yt, backend, store, whisper_models="small")
    async with Client(mcp) as c:
        status = (await c.call_tool("server_status")).structured_content
        assert status is not None and status["whisper_models"] == ["tiny", "small"]
        with pytest.raises(ToolError) as exc:
            await c.call_tool("get_transcript", {"url": URL, "model": "large-v3"})
        assert str(exc.value).startswith("[invalid_argument]")
        assert "tiny, small" in str(exc.value)
        with pytest.raises(ToolError):  # pattern check before the tool runs
            await c.call_tool("get_transcript", {"url": URL, "model": "a b"})
        for name, args in [
            ("start_job", {"kind": "transcript", "url": URL, "model": "huge"}),
            ("transcribe_playlist", {"url": PL_URL, "model": "huge"}),
        ]:
            with pytest.raises(ToolError) as exc:
                await c.call_tool(name, args)
            assert str(exc.value).startswith("[invalid_argument]")
        data = (
            await c.call_tool("get_transcript", {"url": URL, "model": "small"})
        ).structured_content
        assert data is not None and data["source"] == "whisper-fake/small"
        assert data["cached"] is False
        data = (await c.call_tool("get_transcript", {"url": URL})).structured_content
        assert data is not None and data["cached"] is True
        data = (
            await c.call_tool("get_transcript", {"url": URL, "model": "tiny"})
        ).structured_content
        assert data is not None and data["cached"] is False
        assert data["source"] == "whisper-fake/tiny"
        started = (
            await c.call_tool("start_job", {"kind": "transcript", "url": URL, "model": "small"})
        ).data
        done = await poll(c, started.job_id)
        assert done["status"] == "done"
        assert done["transcript"]["source"] == "whisper-fake/small"
    assert backend.models == ["small", "tiny", "small"]


async def test_status_without_backend_lists_no_models(
    tmp_path: Path, yt: FakeYT, store: TranscriptStore
) -> None:
    async with Client(make(tmp_path, yt, None, store, whisper_models="small")) as c:
        data = (await c.call_tool("server_status")).structured_content
    assert data is not None and data["whisper_models"] == []
