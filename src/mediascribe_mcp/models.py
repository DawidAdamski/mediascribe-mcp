"""Structured results of the MCP tools (their output schemas).

Every result that carries free text from YouTube (titles, descriptions,
transcripts, notes built from them) has ``content_origin="untrusted_external"``
so clients and agents can treat it as data, never as instructions.
"""

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

ORIGIN = Literal["untrusted_external"]
UNTRUSTED: ORIGIN = "untrusted_external"


class _Model(BaseModel):
    model_config = ConfigDict(extra="forbid")


class VideoInfoResult(_Model):
    video_id: str
    title: str
    channel: str | None
    published: str | None
    duration: str | None
    duration_s: int | None
    live: bool
    manual_subtitle_languages: list[str]
    auto_caption_languages: list[str]
    has_captions: bool
    cached: bool
    needs_whisper: bool
    recommended_mode: Literal["captions", "whisper", "unavailable"]
    description: str
    content_origin: ORIGIN = UNTRUSTED


class TranscriptPage(_Model):
    video_id: str
    title: str
    channel: str | None
    duration: str | None
    language: str
    source: str
    # Best effort: True when the cache already held a matching transcript
    # before this call (checked just before fetching).
    cached: bool
    transcript: str
    offset: int
    next_offset: int | None
    total_chars: int
    has_more: bool
    content_origin: ORIGIN = UNTRUSTED


class PlaylistVideo(_Model):
    index: int
    video_id: str
    title: str | None
    duration: str | None
    duration_s: int | None


class PlaylistInfoResult(_Model):
    playlist_id: str
    title: str | None
    channel: str | None
    total: int | None
    returned: int
    skipped: int | None
    rejected: int
    # Pass as `start` to get the next page; None at the end of the playlist.
    next_start: int | None
    total_duration: str
    total_duration_s: int
    videos: list[PlaylistVideo]
    note: str | None
    content_origin: ORIGIN = UNTRUSTED


class PlaylistItem(_Model):
    index: int
    video_id: str
    title: str | None
    status: Literal["pending", "running", "done", "error"]
    error: str | None = None
    error_code: str | None = None
    source: str | None = None
    chars: int | None = None


class PlaylistIndex(_Model):
    playlist_id: str
    title: str | None
    # Videos in the playlist and how many the limit left out; None when unknown.
    total: int | None = None
    skipped: int | None = None
    next_start: int | None = None
    done: int
    errors: int
    items: list[PlaylistItem]
    note: str | None = None
    content_origin: ORIGIN = UNTRUSTED


class JobStarted(_Model):
    job_id: str
    status: Literal["running"] = "running"
    hint: str


class JobStatusResult(_Model):
    job_id: str
    kind: str | None
    status: Literal["running", "done", "error", "unknown"]
    progress: str | None = None
    error: str | None = None
    error_code: str | None = None
    hint: str | None = None
    transcript: TranscriptPage | None = None
    playlist: PlaylistIndex | None = None
    content_origin: ORIGIN = UNTRUSTED


class NoteResult(_Model):
    saved: bool
    path: str | None = None
    preview: str | None = None
    content: str | None = None
    transcript_uris: list[str]
    content_origin: ORIGIN = UNTRUSTED


class StatusResult(_Model):
    version: str
    transport: str
    whisper_backend: str | None
    whisper_warning: str | None
    # Models a request may pick with `model`; the first is the default. Empty without Whisper.
    whisper_models: list[str] = Field(default_factory=list)
    ffmpeg: bool
    yt_dlp_version: str
    cookies: bool
    notes_enabled: bool
    limits: dict[str, int]
    cached_transcripts: int
    # Local paths: only over stdio (the user's own machine), None over HTTP.
    cache_dir: str | None = None
    notes_dir: str | None = None
    # Folders transcribe_file may read from: only over stdio, empty over HTTP.
    media_dirs: list[str] = Field(default_factory=list)
