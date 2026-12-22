"""Hardened yt-dlp client: only canonical URLs built from validated ids reach yt-dlp."""

from __future__ import annotations

import json
import os
import shutil
import tempfile
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Literal

import yt_dlp
from yt_dlp.utils import YoutubeDLError

from .captions import Segment, parse_json3, parse_vtt, pick_lang
from .config import Settings, parse_cookies_from_browser
from .errors import (
    FeatureDisabledError,
    InvalidUrlError,
    LimitExceededError,
    NotAvailableError,
    UserFacingError,
)
from .logging_setup import logger
from .urls import VIDEO_ID_RE, YouTubeRef

_LIVE_STATUSES = frozenset({"is_live", "is_upcoming", "post_live"})
_MAX_LANG_LEN = 7
_MAX_LANGS = 30
_DESCRIPTION_MAX = 1500
_AUDIO_BYTES_PER_S = 32_000  # ~256 kb/s
_MAX_SUBTITLE_BYTES = 20 * 1024 * 1024
_GENERIC_FAILURE = "YouTube request failed"


def _str_or_none(value: Any) -> str | None:
    return value if isinstance(value, str) else None


@dataclass
class VideoMeta:
    video_id: str
    title: str
    channel: str | None
    published: str | None
    duration_s: int | None
    live_status: str | None
    original_language: str | None
    manual_langs: list[str] = field(default_factory=list)
    auto_langs: list[str] = field(default_factory=list)
    description: str = ""
    has_captions: bool = False


@dataclass
class CaptionResult:
    segments: list[Segment]
    language: str
    source: Literal["youtube-captions-manual", "youtube-captions-auto"]


@dataclass
class PlaylistEntry:
    video_id: str
    title: str | None
    duration_s: int | None
    position: int = 0  # 1-based place in the playlist


@dataclass
class PlaylistMeta:
    playlist_id: str
    title: str | None
    channel: str | None
    total: int | None
    entries: list[PlaylistEntry]
    rejected: int
    skipped: int | None = None  # videos after this page; None when the total is unknown
    next_start: int | None = None  # position to continue from; None at the end
    hidden: int = 0  # counted in total but never returned by YouTube


def is_live(meta: VideoMeta) -> bool:
    return meta.live_status in _LIVE_STATUSES


class _YdlLogger:
    """Routes all yt-dlp output to our stderr logger at debug level."""

    def debug(self, msg: str) -> None:
        logger.debug("yt-dlp: %s", msg)

    def info(self, msg: str) -> None:
        logger.debug("yt-dlp: %s", msg)

    def warning(self, msg: str) -> None:
        logger.debug("yt-dlp warning: %s", msg)

    def error(self, msg: str) -> None:
        logger.debug("yt-dlp error: %s", msg)


def _base_opts() -> dict[str, Any]:
    """Options common to every call. Cookies are added per call by the client."""
    return {
        "quiet": True,
        "no_warnings": True,
        "noprogress": True,
        "ignoreconfig": True,
        "cachedir": False,
        "noplaylist": True,
        "socket_timeout": 30,
        "allowed_extractors": ["youtube.*", "-generic"],
        "logger": _YdlLogger(),
    }


def map_error(exc: BaseException) -> UserFacingError:
    text = str(exc)
    low = text.lower()
    if "confirm your age" in low or "age-restricted" in low or "age restricted" in low:
        return NotAvailableError("Video is age-restricted")
    if "live event will begin" in low:
        return NotAvailableError("Video is an upcoming stream")
    if "removed by the uploader" in low or "has been removed" in low:
        return NotAvailableError("Video was removed")
    if "members-only" in low or "members only" in low or "join this channel" in low:
        return NotAvailableError("Video is members-only")
    if "not available in your country" in low or "blocked it in your country" in low:
        return NotAvailableError("Video is not available in your region")
    if "sign in to confirm" in low:
        return NotAvailableError(
            "YouTube asks to confirm you are not a bot; provide cookies via "
            "MEDIASCRIBE_YTDLP_COOKIES_FILE, or MEDIASCRIBE_YTDLP_COOKIES_FROM_BROWSER "
            "for a local stdio server"
        )
    if "private video" in low:
        return NotAvailableError("Video is a private video")
    if "video unavailable" in low or "this video is not available" in low:
        return NotAvailableError("Video unavailable")
    if "unsupported url" in low or "no suitable extractor" in low:
        return InvalidUrlError("Unsupported URL")
    logger.debug("yt-dlp request failed: %s", text)
    return NotAvailableError(_GENERIC_FAILURE)


def _lang_codes(pool: Any) -> list[str]:
    if not isinstance(pool, dict):
        return []
    return sorted(k for k in pool if isinstance(k, str) and len(k) <= _MAX_LANG_LEN)[:_MAX_LANGS]


def _published(info: dict[str, Any]) -> str | None:
    raw = info.get("upload_date")
    if isinstance(raw, str) and len(raw) == 8 and raw.isdigit():
        return f"{raw[:4]}-{raw[4:6]}-{raw[6:]}"
    return None


def _int_or_none(value: Any) -> int | None:
    return int(value) if isinstance(value, int | float) and not isinstance(value, bool) else None


def _read_subtitles(files: list[Path]) -> list[Segment]:
    """Segments of the downloaded subtitle file, json3 preferred, VTT as fallback."""
    f = next((p for p in files if p.suffix == ".json3"), files[0])
    if f.stat().st_size > _MAX_SUBTITLE_BYTES:
        raise LimitExceededError("Subtitle file is too large")
    raw = f.read_text(encoding="utf-8", errors="replace")
    try:
        return parse_json3(raw) if f.suffix == ".json3" else parse_vtt(raw)
    except (json.JSONDecodeError, ValueError):
        return parse_vtt(raw)


def _playlist_entries(items: list[Any], start: int) -> list[PlaylistEntry]:
    """Valid entries of a flat playlist page; ``start`` is the position of ``items[0]``."""
    entries: list[PlaylistEntry] = []
    for position, item in enumerate(items, start=start):
        if not isinstance(item, dict):
            continue
        vid = item.get("id")
        # entry["url"] is deliberately never read.
        if not isinstance(vid, str) or not VIDEO_ID_RE.fullmatch(vid):
            continue
        entries.append(
            PlaylistEntry(
                vid,
                _str_or_none(item.get("title")),
                _int_or_none(item.get("duration")),
                position,
            )
        )
    return entries


class YouTubeClient:
    def __init__(
        self,
        settings: Settings,
        ydl_factory: Callable[[dict[str, Any]], Any] | None = None,
    ) -> None:
        self._settings = settings
        self._factory: Callable[[dict[str, Any]], Any] = ydl_factory or yt_dlp.YoutubeDL
        browser = settings.ytdlp_cookies_from_browser
        self._browser = parse_cookies_from_browser(browser) if browser else None

    @contextmanager
    def _opts(self, extra: dict[str, Any] | None = None) -> Iterator[dict[str, Any]]:
        """Base options plus a per-call 0600 copy of the cookies file (removed on exit),
        or the browser to read cookies from (local stdio only, checked at start-up)."""
        opts = _base_opts()
        opts.update(extra or {})
        if self._browser is not None:
            opts["cookiesfrombrowser"] = self._browser
        cookies = self._settings.ytdlp_cookies_file
        if cookies is None:
            yield opts
            return
        with tempfile.TemporaryDirectory(prefix="mediascribe-cookies-") as td:
            copy = Path(td) / "cookies.txt"
            try:
                shutil.copyfile(cookies, copy)
            except OSError:
                raise NotAvailableError("Cookies file is not readable") from None
            os.chmod(copy, 0o600)
            opts["cookiefile"] = str(copy)
            yield opts

    def video_meta(self, ref: YouTubeRef) -> tuple[VideoMeta, dict[str, Any]]:
        if ref.kind != "video" or ref.video_id is None or not VIDEO_ID_RE.fullmatch(ref.video_id):
            raise InvalidUrlError("A video URL is required")
        url = f"https://www.youtube.com/watch?v={ref.video_id}"
        try:
            with self._opts() as opts, self._factory(opts) as ydl:
                info = ydl.extract_info(url, download=False)
        except YoutubeDLError as e:
            raise map_error(e) from None
        if not isinstance(info, dict):
            raise NotAvailableError(_GENERIC_FAILURE)
        manual = info.get("subtitles") or {}
        auto = info.get("automatic_captions") or {}
        meta = VideoMeta(
            video_id=ref.video_id,
            title=_str_or_none(info.get("title")) or "",
            channel=_str_or_none(info.get("channel")) or _str_or_none(info.get("uploader")),
            published=_published(info),
            duration_s=_int_or_none(info.get("duration")),
            live_status=info.get("live_status"),
            original_language=info.get("language"),
            manual_langs=_lang_codes(manual),
            auto_langs=_lang_codes(auto),
            description=str(info.get("description") or "")[:_DESCRIPTION_MAX],
            has_captions=bool(manual) or bool(auto),
        )
        return meta, info

    def fetch_captions(
        self, ref: YouTubeRef, lang: str, meta: VideoMeta, info: dict[str, Any]
    ) -> CaptionResult | None:
        if ref.video_id is None or not VIDEO_ID_RE.fullmatch(ref.video_id):
            raise InvalidUrlError("A video URL is required")
        url = f"https://www.youtube.com/watch?v={ref.video_id}"
        pools: tuple[tuple[Literal["manual", "auto"], Any], ...] = (
            ("manual", info.get("subtitles") or {}),
            ("auto", info.get("automatic_captions") or {}),
        )
        for source, pool in pools:
            chosen = pick_lang(pool, lang, meta.original_language)
            if not chosen:
                continue
            segs = self._download_captions(url, source, chosen)
            if segs:
                return CaptionResult(
                    segs,
                    chosen,
                    "youtube-captions-manual" if source == "manual" else "youtube-captions-auto",
                )
        return None

    def _download_captions(
        self, url: str, source: Literal["manual", "auto"], lang: str
    ) -> list[Segment]:
        """Captions of one source and language; empty when there are none to use.

        A generic or "Unsupported" yt-dlp failure means this track is unusable
        (the caller tries the next source); any other failure is raised.
        """
        with tempfile.TemporaryDirectory(prefix="mediascribe-subs-") as td:
            extra = {
                "skip_download": True,
                "writesubtitles": source == "manual",
                "writeautomaticsub": source == "auto",
                "subtitleslangs": [lang],
                "subtitlesformat": "json3/vtt/best",
                "outtmpl": str(Path(td) / "sub.%(ext)s"),
            }
            try:
                with self._opts(extra) as opts, self._factory(opts) as ydl:
                    ydl.download([url])
            except YoutubeDLError as e:
                mapped = map_error(e)
                if mapped.message != _GENERIC_FAILURE and "Unsupported" not in mapped.message:
                    raise mapped from None
                logger.debug("caption download failed: %s", e)
                return []
            files = sorted(p for p in Path(td).iterdir() if p.is_file())
            return _read_subtitles(files) if files else []

    def playlist(self, ref: YouTubeRef, limit: int, start: int = 1) -> PlaylistMeta:
        """One page: up to ``limit`` videos from the 1-based position ``start``."""
        if ref.kind != "playlist" or ref.playlist_id is None or ref.playlist_url is None:
            raise InvalidUrlError("A playlist URL is required")
        extra = {"extract_flat": "in_playlist", "noplaylist": False}
        extra |= {"playliststart": start, "playlistend": start + limit - 1}
        try:
            with self._opts(extra) as opts, self._factory(opts) as ydl:
                info = ydl.extract_info(ref.playlist_url, download=False)
        except YoutubeDLError as e:
            raise map_error(e) from None
        if not isinstance(info, dict):
            raise NotAvailableError(_GENERIC_FAILURE)
        raw_entries = list(info.get("entries") or [])
        entries = _playlist_entries(raw_entries, start)
        rejected = len(raw_entries) - len(entries)
        returned = len(raw_entries)
        total = _int_or_none(info.get("playlist_count"))
        after = start + returned  # position right behind this page
        missing = None if total is None else max(total - after + 1, 0)
        # A short page is the end even when the total says more (YouTube counts videos
        # it does not return), so paging by next_start always terminates.
        full = returned >= limit
        next_start = after if full and missing != 0 else None
        return PlaylistMeta(
            playlist_id=ref.playlist_id,
            title=_str_or_none(info.get("title")),
            channel=_str_or_none(info.get("channel")) or _str_or_none(info.get("uploader")),
            total=total,
            entries=entries,
            rejected=rejected,
            skipped=missing if missing is None or full else 0,
            next_start=next_start,
            hidden=0 if full else missing or 0,
        )

    def download_audio(self, ref: YouTubeRef, dest_dir: Path, max_duration_s: int) -> Path:
        if ref.video_id is None or not VIDEO_ID_RE.fullmatch(ref.video_id):
            raise InvalidUrlError("A video URL is required")
        if shutil.which("ffmpeg") is None:
            raise FeatureDisabledError("ffmpeg is not installed")
        url = f"https://www.youtube.com/watch?v={ref.video_id}"

        rejected: list[str] = []

        def match_filter(info: dict[str, Any], *, incomplete: Any = False) -> str | None:
            # yt-dlp calls this twice: before format selection with `incomplete`
            # truthy (a set of field names, not a bool), then with the full info.
            # Only the final call may reject for a missing duration.
            if info.get("live_status") in _LIVE_STATUSES or info.get("is_live"):
                rejected.append("Video is a live or upcoming stream")
                return "live or upcoming stream"
            if not incomplete and _int_or_none(info.get("duration")) is None:
                rejected.append("Video has an unknown duration")
                return "unknown duration"
            return None

        extra = {
            "format": "bestaudio/best",
            "max_filesize": max_duration_s * _AUDIO_BYTES_PER_S,
            "match_filter": match_filter,
            "outtmpl": str(dest_dir / "audio.%(ext)s"),
            "postprocessors": [{"key": "FFmpegExtractAudio", "preferredcodec": "wav"}],
            "postprocessor_args": {"extractaudio": ["-ar", "16000", "-ac", "1"]},
        }
        try:
            with self._opts(extra) as opts, self._factory(opts) as ydl:
                ydl.download([url])
        except YoutubeDLError as e:
            raise map_error(e) from None
        wav = dest_dir / "audio.wav"
        if wav.is_file():
            return wav
        if rejected:
            raise NotAvailableError(rejected[0])
        raise NotAvailableError("Could not download the audio track")


__all__ = [
    "map_error",
    "CaptionResult",
    "PlaylistEntry",
    "PlaylistMeta",
    "VideoMeta",
    "YouTubeClient",
    "is_live",
]
