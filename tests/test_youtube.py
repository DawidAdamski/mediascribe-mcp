import json
import stat
from pathlib import Path
from typing import Any

import pytest
from yt_dlp.utils import DownloadError

from mediascribe_mcp import youtube
from mediascribe_mcp.config import Settings, load_settings
from mediascribe_mcp.errors import FeatureDisabledError, InvalidUrlError, UserFacingError
from mediascribe_mcp.urls import parse_youtube_url, video_ref
from mediascribe_mcp.youtube import VideoMeta, YouTubeClient, _base_opts, is_live, map_error

VID = "dQw4w9WgXcQ"
JSON3 = json.dumps({"events": [{"tStartMs": 1000, "segs": [{"utf8": "hello"}]}]})
VTT = "WEBVTT\n\n00:00:01.000 --> 00:00:02.000\nhello vtt\n"


class FakeYdl:
    def __init__(self, opts: dict[str, Any], owner: "Fake") -> None:
        self.opts = opts
        self.owner = owner

    def __enter__(self) -> "FakeYdl":
        self.owner.opts.append(self.opts)
        return self

    def __exit__(self, *a: object) -> None:
        return None

    def extract_info(self, url: str, download: bool = False) -> dict[str, Any]:
        self.owner.urls.append(url)
        if self.owner.error:
            raise self.owner.error
        return self.owner.info

    def download(self, urls: list[str]) -> None:
        self.owner.urls.extend(urls)
        if self.owner.error:
            raise self.owner.error
        self.owner.cookiefile_seen = self.opts.get("cookiefile")
        if self.owner.cookiefile_seen:
            self.owner.cookie_mode = stat.S_IMODE(Path(self.owner.cookiefile_seen).stat().st_mode)
        tmpl = Path(self.opts["outtmpl"])
        for name, content in self.owner.files.items():
            (tmpl.parent / name).write_text(content, encoding="utf-8")


class Fake:
    def __init__(self, info: dict[str, Any] | None = None, files: dict[str, str] | None = None):
        self.info = info or {}
        self.files = files or {}
        self.opts: list[dict[str, Any]] = []
        self.urls: list[str] = []
        self.error: Exception | None = None
        self.cookiefile_seen: str | None = None
        self.cookie_mode: int | None = None

    def __call__(self, opts: dict[str, Any]) -> FakeYdl:
        return FakeYdl(opts, self)


def settings(**env: str) -> Settings:
    return load_settings({f"MEDIASCRIBE_{k.upper()}": v for k, v in env.items()})


def meta(**kw: Any) -> VideoMeta:
    base: dict[str, Any] = {
        "video_id": VID,
        "title": "t",
        "channel": None,
        "published": None,
        "duration_s": 10,
        "live_status": "not_live",
        "original_language": None,
    }
    return VideoMeta(**{**base, **kw})


def client(fake: Fake, **env: str) -> YouTubeClient:
    return YouTubeClient(settings(**env), fake)


def test_base_opts_secure() -> None:
    o = _base_opts()
    assert "nocheckcertificate" not in o
    assert o["cachedir"] is False and o["noplaylist"] is True and o["ignoreconfig"] is True
    assert o["allowed_extractors"] and "cookiefile" not in o
    assert o["quiet"] and o["no_warnings"] and o["noprogress"] and o["logger"]


def test_only_canonical_url_passed() -> None:
    fake = Fake({"title": "x"})
    client(fake).video_meta(parse_youtube_url("youtu.be/dQw4w9WgXcQ?si=x"))
    assert fake.urls == [f"https://www.youtube.com/watch?v={VID}"]


def test_auto_langs_filtered() -> None:
    auto = {f"l{i:03d}": [] for i in range(118)} | {"pl-en": [], "zh-Hans-en": []}
    m, _ = client(Fake({"automatic_captions": auto})).video_meta(video_ref(VID))
    assert len(m.auto_langs) <= 30 and all(len(c) <= 7 for c in m.auto_langs)
    assert "zh-Hans-en" not in m.auto_langs and m.has_captions


def test_meta_fields() -> None:
    info = {"title": "T", "upload_date": "20240131", "duration": 61, "description": "d" * 3000}
    m, raw = client(Fake(info)).video_meta(video_ref(VID))
    assert m.published == "2024-01-31" and m.duration_s == 61 and len(m.description) == 1500
    assert not m.has_captions and raw is info


def test_has_captions_uses_unfiltered_info() -> None:
    m, _ = client(Fake({"automatic_captions": {"zh-Hans-en": []}})).video_meta(video_ref(VID))
    assert m.auto_langs == [] and m.has_captions


def test_manual_captions_preferred() -> None:
    fake = Fake(files={"sub.en.json3": JSON3})
    info = {"subtitles": {"en": []}, "automatic_captions": {"en": []}}
    r = client(fake).fetch_captions(video_ref(VID), "en", meta(), info)
    assert r is not None and r.source == "youtube-captions-manual" and r.language == "en"
    assert fake.opts[0]["writesubtitles"] is True
    assert fake.opts[0]["subtitlesformat"] == "json3/vtt/best"


def test_auto_used_when_no_manual() -> None:
    fake = Fake(files={"sub.en.json3": JSON3})
    r = client(fake).fetch_captions(
        video_ref(VID), "en", meta(), {"automatic_captions": {"en": []}}
    )
    assert r is not None and r.source == "youtube-captions-auto"


def test_vtt_fallback_on_bad_json3() -> None:
    fake = Fake(files={"sub.en.json3": VTT})
    r = client(fake).fetch_captions(video_ref(VID), "en", meta(), {"subtitles": {"en": []}})
    assert r is not None and r.segments[0].text == "hello vtt"


def test_no_captions_returns_none() -> None:
    fake = Fake()
    assert client(fake).fetch_captions(video_ref(VID), "en", meta(), {}) is None
    assert fake.opts == []
    # track advertised but nothing downloaded
    assert (
        client(fake).fetch_captions(video_ref(VID), "en", meta(), {"subtitles": {"en": []}}) is None
    )


def test_playlist_uses_flat_and_limit() -> None:
    fake = Fake({"title": "P", "playlist_count": 3, "entries": []})
    ref = parse_youtube_url("https://www.youtube.com/playlist?list=PLabcdefghijkl")
    client(fake).playlist(ref, 25)
    assert fake.opts[0]["extract_flat"] == "in_playlist"
    assert fake.opts[0]["playlistend"] == 25 and fake.opts[0]["noplaylist"] is False


def test_playlist_rejects_bad_entries() -> None:
    entries = [
        {"id": "../../x", "url": "https://evil.com"},
        {"id": VID, "url": "https://evil.com", "title": "ok", "duration": 5},
        {"id": VID + "\n", "url": "https://evil.com"},
    ]
    fake = Fake({"entries": entries, "playlist_count": None})
    ref = parse_youtube_url("https://www.youtube.com/playlist?list=PLabcdefghijkl")
    pm = client(fake).playlist(ref, 25)
    assert [e.video_id for e in pm.entries] == [VID] and pm.rejected == 2
    assert pm.total is None and pm.skipped is None
    assert not any("evil.com" in u for u in fake.urls)


def test_playlist_skipped_known_total() -> None:
    fake = Fake({"entries": [{"id": VID}], "playlist_count": 5})
    ref = parse_youtube_url("https://www.youtube.com/playlist?list=PLabcdefghijkl")
    pm = client(fake).playlist(ref, 1)
    assert pm.skipped == 4 and pm.next_start == 2 and pm.hidden == 0


@pytest.mark.parametrize(
    ("start", "returned", "total", "next_start", "skipped", "hidden"),
    [
        (1, 2, 5, 3, 3, 0),  # a full page with more behind it
        (3, 2, 5, 5, 1, 0),
        (4, 2, 5, None, 0, 0),  # a full page that ends exactly at the end
        (5, 1, 5, None, 0, 0),  # a short last page
        (9, 0, 5, None, 0, 0),  # past the end
        (1, 1, 5, None, 0, 4),  # short although the total says more: never loop on it
        (1, 0, 5, None, 0, 5),
        (1, 2, None, 3, None, 0),  # unknown total: a full page may have a successor
        (3, 1, None, None, None, 0),
    ],
)
def test_playlist_pages(
    start: int,
    returned: int,
    total: int | None,
    next_start: int | None,
    skipped: int | None,
    hidden: int,
) -> None:
    fake = Fake({"entries": [{"id": VID}] * returned, "playlist_count": total})
    ref = parse_youtube_url("https://www.youtube.com/playlist?list=PLabcdefghijkl")
    pm = client(fake).playlist(ref, 2, start)
    assert fake.opts[0]["playliststart"] == start
    assert fake.opts[0]["playlistend"] == start + 1
    assert (pm.next_start, pm.skipped, pm.hidden) == (next_start, skipped, hidden)


def test_playlist_positions_count_rejected_entries() -> None:
    fake = Fake({"entries": [{"id": "bad"}, {"id": VID}, None, {"id": VID}], "playlist_count": 99})
    ref = parse_youtube_url("https://www.youtube.com/playlist?list=PLabcdefghijkl")
    pm = client(fake).playlist(ref, 4, 11)
    assert [e.position for e in pm.entries] == [12, 14]
    assert pm.rejected == 2 and pm.next_start == 15


def test_live_status() -> None:
    assert is_live(meta(live_status="is_live")) and is_live(meta(live_status="is_upcoming"))
    assert not is_live(meta(live_status="not_live")) and not is_live(meta(live_status=None))


def test_download_audio_limits(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(youtube.shutil, "which", lambda _: "/usr/bin/ffmpeg")
    fake = Fake(files={"audio.wav": "x"})
    out = client(fake).download_audio(video_ref(VID), tmp_path, 240 * 60)
    assert out.name == "audio.wav"
    o = fake.opts[0]
    assert o["max_filesize"] == 240 * 60 * 32_000 and callable(o["match_filter"])
    assert o["match_filter"]({"live_status": "is_live"}) is not None
    assert o["match_filter"]({"live_status": "not_live", "duration": 9}) is None


def test_ffmpeg_missing(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(youtube.shutil, "which", lambda _: None)
    fake = Fake()
    with pytest.raises(FeatureDisabledError):
        client(fake).download_audio(video_ref(VID), tmp_path, 60)
    assert fake.opts == []


@pytest.mark.parametrize(
    ("msg", "code", "needle"),
    [
        (
            "ERROR: Sign in to confirm you're not a bot",
            "not_available",
            "MEDIASCRIBE_YTDLP_COOKIES_FROM_BROWSER for a local stdio server",
        ),
        ("ERROR: Private video. Sign in", "not_available", "private video"),
        ("ERROR: Video unavailable", "not_available", "unavailable"),
        ("ERROR: Sign in to confirm your age", "not_available", "age-restricted"),
        ("ERROR: Unsupported URL: https://example.com/x", "invalid_url", "Unsupported"),
        (
            "ERROR: No suitable extractor found for URL https://e.com/x",
            "invalid_url",
            "Unsupported",
        ),
        ("ERROR: This video has been removed by the uploader", "not_available", "removed"),
        ("ERROR: Join this channel to get access (members-only)", "not_available", "members"),
        ("ERROR: not available in your country", "not_available", "region"),
        ("ERROR: This live event will begin in 2 hours", "not_available", "upcoming stream"),
        ("ERROR: boom /home/user/secret", "not_available", "YouTube request failed"),
    ],
)
def test_error_mapping(msg: str, code: str, needle: str) -> None:
    err = map_error(DownloadError(msg))
    assert isinstance(err, UserFacingError) and err.code == code and needle in err.message
    assert "/home" not in err.message


def test_download_error_mapped_in_video_meta() -> None:
    fake = Fake()
    fake.error = DownloadError("ERROR: Private video")
    with pytest.raises(UserFacingError) as ei:
        client(fake).video_meta(video_ref(VID))
    assert ei.value.code == "not_available"


def test_cookies_copied_per_call(tmp_path: Path) -> None:
    src = tmp_path / "cookies.txt"
    src.write_text("# Netscape\nsecret", encoding="utf-8")
    src.chmod(0o644)
    fake = Fake(files={"sub.en.json3": JSON3})
    c = client(fake, ytdlp_cookies_file=str(src))
    c.fetch_captions(video_ref(VID), "en", meta(), {"subtitles": {"en": []}})
    seen = fake.cookiefile_seen
    assert seen and seen != str(src) and fake.cookie_mode == 0o600
    assert not Path(seen).parent.exists()
    assert src.read_text(encoding="utf-8") == "# Netscape\nsecret"
    assert stat.S_IMODE(src.stat().st_mode) == 0o644


def test_cookies_from_browser_passed_to_ytdlp() -> None:
    fake = Fake({"title": "x"})
    client(fake, ytdlp_cookies_from_browser="firefox:work").video_meta(video_ref(VID))
    (opts,) = fake.opts
    assert opts["cookiesfrombrowser"] == ("firefox", "work", None, None)
    assert "cookiefile" not in opts


def test_no_browser_cookies_by_default() -> None:
    fake = Fake({"title": "x"})
    client(fake).video_meta(video_ref(VID))
    assert "cookiesfrombrowser" not in fake.opts[0]


def test_playlist_ref_rejected_for_video_meta() -> None:
    ref = parse_youtube_url("https://www.youtube.com/playlist?list=PLabcdefghijkl")
    with pytest.raises(InvalidUrlError):
        client(Fake()).video_meta(ref)


def test_real_ydl_rejects_non_youtube() -> None:
    import yt_dlp

    with (
        yt_dlp.YoutubeDL(_base_opts()) as ydl,
        pytest.raises(DownloadError, match="Unsupported URL|No suitable extractor"),
    ):
        ydl.extract_info("https://example.com/video.mp4", download=False)


def _audio(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, fake: Fake) -> Path:
    monkeypatch.setattr(youtube.shutil, "which", lambda _: "/usr/bin/ffmpeg")
    return client(fake).download_audio(video_ref(VID), tmp_path, 60)


def test_audio_filter_rejects_unknown_duration_with_reason(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    fake = Fake()
    orig = FakeYdl.download

    def dl(self: FakeYdl, urls: list[str]) -> None:
        assert self.opts["match_filter"]({"live_status": "not_live", "duration": None})
        orig(self, urls)

    monkeypatch.setattr(FakeYdl, "download", dl)
    with pytest.raises(UserFacingError, match="unknown duration"):
        _audio(tmp_path, monkeypatch, fake)


def test_audio_filter_skips_duration_check_when_incomplete(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(youtube.shutil, "which", lambda _: "/usr/bin/ffmpeg")
    fake = Fake(files={"audio.wav": "x"})
    client(fake).download_audio(video_ref(VID), tmp_path, 60)
    mf = fake.opts[0]["match_filter"]
    info = {"live_status": "not_live", "duration": None}
    # yt-dlp passes a set of format field names as `incomplete` before format selection.
    assert mf(info, incomplete={"format_id", "url"}) is None
    assert mf(info, incomplete=True) is None
    assert mf({"live_status": "is_live"}, incomplete=True) is not None
    assert mf(info, incomplete=False) is not None


def test_audio_filter_live_reason(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    fake = Fake()

    def dl(self: FakeYdl, urls: list[str]) -> None:
        assert self.opts["match_filter"]({"live_status": "is_upcoming", "duration": 5})

    monkeypatch.setattr(FakeYdl, "download", dl)
    with pytest.raises(UserFacingError, match="live or upcoming"):
        _audio(tmp_path, monkeypatch, fake)


def test_audio_ignores_part_files(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    with pytest.raises(UserFacingError):
        _audio(tmp_path, monkeypatch, Fake(files={"audio.webm.part": "x"}))


def test_captions_reraise_fatal_errors() -> None:
    fake = Fake()
    fake.error = DownloadError("ERROR: Sign in to confirm you're not a bot")
    with pytest.raises(UserFacingError, match="COOKIES_FILE"):
        client(fake).fetch_captions(video_ref(VID), "en", meta(), {"subtitles": {"en": []}})


def test_captions_swallow_subtitle_problems() -> None:
    fake = Fake()
    fake.error = DownloadError("ERROR: Unable to download subtitles: HTTP 429")
    r = client(fake).fetch_captions(video_ref(VID), "en", meta(), {"subtitles": {"en": []}})
    assert r is None


def test_captions_size_cap(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(youtube, "_MAX_SUBTITLE_BYTES", 5)
    fake = Fake(files={"sub.en.json3": JSON3})
    with pytest.raises(UserFacingError) as ei:
        client(fake).fetch_captions(video_ref(VID), "en", meta(), {"subtitles": {"en": []}})
    assert ei.value.code == "limit_exceeded"


def test_non_str_titles_coerced() -> None:
    m, _ = client(Fake({"title": 5, "channel": ["x"], "uploader": 3})).video_meta(video_ref(VID))
    assert m.title == "" and m.channel is None
    ref = parse_youtube_url("https://www.youtube.com/playlist?list=PLabcdefghijkl")
    pm = client(Fake({"title": 1, "entries": [{"id": VID, "title": 2}]})).playlist(ref, 5)
    assert pm.title is None and pm.entries[0].title is None
