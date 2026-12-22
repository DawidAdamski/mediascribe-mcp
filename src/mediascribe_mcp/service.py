"""Transcript service: cache, then captions, then Whisper through the work queue.

Captions and cache hits never touch the ``WorkQueue``; only Whisper runs (one
download + transcription per video, language and model) do. The queue key is
``"<id>|whisper|<lang>|<model>"`` for every mode, so a concurrent ``mode="auto"``
and ``mode="whisper"`` request for the same uncaptioned video share one run.

A request may pick a Whisper model from the allowlist (``allowed_models``). An
explicit ``model`` is satisfied only by a cached Whisper result of that model
(``source`` "whisper-<engine>/<model>"); without one, any cached Whisper result
will do. Captions always satisfy a ``mode="auto"`` request, whatever the model.

Exceptions raised here (and by the leaves) never carry transcript text: they
may be logged.
"""

from __future__ import annotations

import hashlib
import os
import shutil
import subprocess
import tempfile
from collections.abc import Callable
from concurrent.futures import Future
from datetime import UTC, datetime
from pathlib import Path
from typing import Literal

from .captions import Segment, to_plain, to_timed
from .config import Settings
from .errors import (
    FeatureDisabledError,
    InvalidArgumentError,
    InvalidUrlError,
    LimitExceededError,
    NotAvailableError,
    PathNotAllowedError,
    TimeoutExceededError,
)
from .jobs import ProgressFn, WorkQueue
from .logging_setup import logger
from .store import LANG_RE, Transcript, TranscriptStore, check_lang, kind_of
from .urls import VIDEO_ID_RE, YouTubeRef
from .whisper import WhisperBackend, WhisperResult, allowed_models, model_of
from .whisper.local import communicate_or_kill
from .youtube import VideoMeta, YouTubeClient, is_live

Mode = Literal["auto", "captions", "whisper"]

MEDIA_EXTENSIONS = frozenset(
    {".mp3", ".m4a", ".wav", ".mp4", ".mov", ".mkv", ".webm", ".ogg", ".opus", ".flac", ".aac"}
)
# Demuxers allowed for local files (-format_whitelist), one per container family
# of MEDIA_EXTENSIONS: mp3; mov = mov,mp4,m4a; wav; matroska = mkv,webm;
# ogg = ogg,opus; flac; aac (ADTS). Playlist/indirection demuxers (hls, concat,
# image2, ...) are refused even if a file is renamed to an allowed extension.
FORMAT_WHITELIST = "mp3,mov,wav,matroska,ogg,flac,aac"
FFMPEG_TIMEOUT_S = 3600
FFPROBE_TIMEOUT_S = 60
UNKNOWN_LANG = "und"

_which = shutil.which


def _run_tool(cmd: list[str], timeout_s: float) -> tuple[int, str, str]:
    """Run ffmpeg/ffprobe: no stdin, captured output, own process group killed on abort."""
    try:
        proc = subprocess.Popen(
            cmd,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            start_new_session=True,
        )
    except OSError:
        raise FeatureDisabledError(f"{cmd[0]} is not installed") from None
    try:
        out, err = communicate_or_kill(proc, None, timeout_s)
    except subprocess.TimeoutExpired:
        raise TimeoutExceededError(f"{cmd[0]} exceeded the {int(timeout_s)}s limit") from None
    return (
        proc.returncode,
        out.decode("utf-8", errors="replace"),
        err.decode("utf-8", errors="replace"),
    )


def _done(t: Transcript) -> Future[Transcript]:
    fut: Future[Transcript] = Future()
    fut.set_result(t)
    return fut


def _now() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds")


def _report(progress: ProgressFn | None, stage: str) -> None:
    if progress is not None:
        progress(stage)


def _video_id(ref: YouTubeRef) -> str:
    if ref.kind != "video" or ref.video_id is None or not VIDEO_ID_RE.fullmatch(ref.video_id):
        raise InvalidUrlError("A video URL is required")
    return ref.video_id


def _lang_key(detected: str, requested: str) -> str:
    """Language stored with a Whisper result (it becomes the cache key).

    An explicit request wins (Whisper was forced to it). With ``auto`` the
    detected code is used when it is a valid key, otherwise ``und``.
    """
    if requested != "auto":
        return requested
    return _valid_lang(detected)


def _valid_lang(code: str) -> str:
    if code != "auto" and LANG_RE.fullmatch(code):
        return code
    return UNKNOWN_LANG


def model_filter(model: str | None) -> Callable[[Transcript], bool] | None:
    """Cache filter for an explicit ``model``: captions pass, Whisper results only
    when they were made with that model. ``None`` (no model asked) accepts all."""
    if model is None:
        return None

    def accept(t: Transcript) -> bool:
        return kind_of(t.source) != "whisper" or model_of(t.source) == model

    return accept


def _texts(segments: list[Segment]) -> tuple[str, str]:
    if not segments:
        raise NotAvailableError("Transcription produced no text")
    return to_plain(segments), to_timed(segments)


def _file_transcript(
    file_id: str, path: Path, duration_s: int | None, result: WhisperResult, lang: str
) -> Transcript:
    plain, timed = _texts(result.segments)
    return Transcript(
        video_id=file_id,
        url=path.as_uri(),
        title=path.name,
        channel=None,
        published=None,
        duration_s=duration_s,
        language=_lang_key(result.language, lang),
        source=result.source,
        plain_text=plain,
        timed_text=timed,
        created=_now(),
    )


class TranscriptService:
    def __init__(
        self,
        settings: Settings,
        yt: YouTubeClient,
        store: TranscriptStore,
        whisper: WhisperBackend | None,
        queue: WorkQueue,
    ) -> None:
        self._settings = settings
        self._yt = yt
        self._store = store
        self._whisper = whisper
        self._queue = queue

    @property
    def allowed_models(self) -> list[str]:
        """Models a request may pick; the first is the default."""
        return allowed_models(self._settings, self._whisper)

    def check_model(self, model: str | None) -> str | None:
        """Validate a requested model against the allowlist (never arbitrary repos)."""
        if model is None:
            return None
        allowed = self.allowed_models
        if not allowed:
            raise FeatureDisabledError("Whisper transcription is disabled on this server")
        if model not in allowed:
            raise InvalidArgumentError(
                f"Unknown Whisper model; allowed models: {', '.join(allowed)}"
            )
        return model

    def _queue_key(self, item_id: str, lang: str, model: str | None) -> str:
        default = self.allowed_models[0] if self.allowed_models else ""
        return f"{item_id}|whisper|{lang}|{model or default}"

    @property
    def _max_duration_s(self) -> int:
        return self._settings.max_duration_min * 60

    @property
    def _timeout_s(self) -> int:
        return self._settings.whisper_timeout_min * 60

    def peek(
        self, ref: YouTubeRef, mode: str, lang: str, model: str | None = None
    ) -> Transcript | None:
        """Cache lookup only; no network, no queue."""
        return self._store.get(_video_id(ref), mode, lang, model_filter(model))

    def get(
        self,
        ref: YouTubeRef,
        mode: Mode,
        lang: str,
        progress: ProgressFn | None = None,
        model: str | None = None,
    ) -> Transcript:
        """Blocking variant of ``start``; for coordinator threads, never an event loop."""
        return self.start(ref, mode, lang, progress, model).result()

    def start(  # noqa: C901 - cache, captions, then Whisper limits, in order
        self,
        ref: YouTubeRef,
        mode: Mode,
        lang: str,
        progress: ProgressFn | None = None,
        model: str | None = None,
    ) -> Future[Transcript]:
        """Cache, metadata and captions run here (blocking, seconds); a Whisper run
        is handed to the work queue and its Future returned without waiting."""
        vid = _video_id(ref)
        lang = check_lang(lang)  # normalised: "EN" and "en" share cache and queue key
        model = self.check_model(model)
        accept = model_filter(model)
        cached = self._store.get(vid, mode, lang, accept)
        if cached is not None:
            return _done(cached)

        meta, info = self._yt.video_meta(ref)
        if mode != "whisper":
            _report(progress, "captions")
            caps = self._yt.fetch_captions(ref, lang, meta, info)
            if caps is not None:
                plain, timed = _texts(caps.segments)
                t = self._transcript(ref, meta, _valid_lang(caps.language), caps.source)
                t.plain_text, t.timed_text = plain, timed
                self._store.put(t)
                return _done(t)
            if mode == "captions":
                raise NotAvailableError("This video has no captions; use mode='auto' or 'whisper'")

        whisper = self._whisper
        if whisper is None:
            raise FeatureDisabledError("Whisper transcription is disabled on this server")
        if is_live(meta):
            raise NotAvailableError("Live streams and premieres are not supported")
        if meta.duration_s is None:
            raise NotAvailableError("Unknown duration")
        if meta.duration_s > self._max_duration_s:
            raise LimitExceededError(
                f"Video is {meta.duration_s // 60} min long; "
                f"the limit is {self._settings.max_duration_min} min"
            )

        def leaf() -> Transcript:
            # Recheck inside the leaf: a run that just finished may have filled the cache.
            hit = self._store.get(vid, "whisper", lang, accept)
            if hit is not None:
                return hit
            _report(progress, "downloading audio")
            with tempfile.TemporaryDirectory(dir=self._store.work_dir(), prefix="dl-") as td:
                audio = self._yt.download_audio(ref, Path(td), self._max_duration_s)
                _report(progress, "transcribing")
                result = whisper.transcribe(audio, lang, timeout_s=self._timeout_s, model=model)
            plain, timed = _texts(result.segments)
            t = self._transcript(ref, meta, _lang_key(result.language, lang), result.source)
            t.plain_text, t.timed_text = plain, timed
            self._store.put(t)
            return t

        return self._queue.run(self._queue_key(vid, lang, model), leaf)

    def transcribe_file(
        self,
        path: str,
        lang: str,
        progress: ProgressFn | None = None,
        model: str | None = None,
    ) -> Transcript:
        """Blocking variant of ``start_file``."""
        return self.start_file(path, lang, progress, model).result()

    def start_file(
        self,
        path: str,
        lang: str,
        progress: ProgressFn | None = None,
        model: str | None = None,
    ) -> Future[Transcript]:
        """Transcribe a local media file inside one of ``media_dirs``.

        The path is checked by ``_resolve_media_path``. Duration is limited by
        ``max_duration_min`` through ffprobe when it is installed; without
        ffprobe (or when it reports no duration) only the Whisper timeout
        (``whisper_timeout_min``) bounds the job.
        """
        if not self._settings.media_dirs:
            raise FeatureDisabledError(
                "Local file transcription is disabled (MEDIASCRIBE_MEDIA_DIRS)"
            )
        whisper = self._whisper
        if whisper is None:
            raise FeatureDisabledError("Whisper transcription is disabled on this server")
        lang = check_lang(lang)
        model = self.check_model(model)
        accept = model_filter(model)
        resolved, st = self._resolve_media_path(path)
        if _which("ffmpeg") is None:
            raise FeatureDisabledError("ffmpeg is not installed")

        digest = hashlib.sha256(f"{resolved}|{st.st_mtime_ns}".encode()).hexdigest()
        file_id = "file-" + digest[:12]
        cached = self._store.get(file_id, "whisper", lang, accept)
        if cached is not None:
            return _done(cached)

        def leaf() -> Transcript:
            hit = self._store.get(file_id, "whisper", lang, accept)
            if hit is not None:
                return hit
            duration = self._probe_duration(resolved)
            if duration is not None and duration > self._max_duration_s:
                raise LimitExceededError(
                    f"File is {duration // 60} min long; "
                    f"the limit is {self._settings.max_duration_min} min"
                )
            _report(progress, "converting audio")
            with tempfile.TemporaryDirectory(dir=self._store.work_dir(), prefix="file-") as td:
                wav = Path(td) / "audio.wav"
                self._convert(resolved, wav)
                _report(progress, "transcribing")
                result = whisper.transcribe(wav, lang, timeout_s=self._timeout_s, model=model)
            t = _file_transcript(file_id, resolved, duration, result, lang)
            self._store.put(t)
            return t

        return self._queue.run(self._queue_key(file_id, lang, model), leaf)

    def _resolve_media_path(self, path: str) -> tuple[Path, os.stat_result]:
        """The resolved path of an allowed media file and its stat.

        The allowlist is checked on the resolved path (symlinks followed) before
        existence, so nothing is revealed about paths outside it.
        """
        try:
            resolved = Path(path).expanduser().resolve(strict=False)
            roots = [d.expanduser().resolve(strict=False) for d in self._settings.media_dirs]
        except (OSError, RuntimeError, ValueError):
            raise PathNotAllowedError("Path is not allowed") from None
        if not any(resolved.is_relative_to(root) for root in roots):
            raise PathNotAllowedError("Path is outside the allowed media directories")
        if resolved.suffix.lower() not in MEDIA_EXTENSIONS:
            raise PathNotAllowedError("Unsupported file type")
        try:
            st = resolved.stat()
        except (OSError, ValueError):
            raise NotAvailableError("File not found") from None
        if not resolved.is_file():
            raise NotAvailableError("File not found")
        return resolved, st

    @staticmethod
    def _probe_duration(src: Path) -> int | None:
        if _which("ffprobe") is None:
            return None
        code, out, err = _run_tool(
            [
                "ffprobe",
                "-v",
                "error",
                "-protocol_whitelist",
                "file,pipe",
                "-format_whitelist",
                FORMAT_WHITELIST,
                "-show_entries",
                "format=duration",
                "-of",
                "default=noprint_wrappers=1:nokey=1",
                str(src),
            ],
            FFPROBE_TIMEOUT_S,
        )
        if code != 0:
            logger.error("ffprobe failed: %s", err[-500:])
            raise NotAvailableError("Could not read the media file")
        try:
            return int(float(out.strip()))
        except ValueError:
            return None  # e.g. "N/A": fall back to the Whisper timeout

    @staticmethod
    def _convert(src: Path, wav: Path) -> None:
        cmd = [
            "ffmpeg",
            "-nostdin",
            "-y",
            "-protocol_whitelist",
            "file,pipe",
            "-format_whitelist",
            FORMAT_WHITELIST,
            "-i",
            str(src),
            "-ar",
            "16000",
            "-ac",
            "1",
            "-vn",
            str(wav),
        ]
        code, _, err = _run_tool(cmd, FFMPEG_TIMEOUT_S)
        if code != 0 or not wav.is_file():
            logger.error("ffmpeg conversion failed: %s", err[-500:])
            raise NotAvailableError("Could not decode the media file")

    @staticmethod
    def _transcript(ref: YouTubeRef, meta: VideoMeta, language: str, source: str) -> Transcript:
        return Transcript(
            video_id=_video_id(ref),
            url=f"https://www.youtube.com/watch?v={_video_id(ref)}",
            title=meta.title,
            channel=meta.channel,
            published=meta.published,
            duration_s=meta.duration_s,
            language=language,
            source=source,
            plain_text="",
            timed_text="",
            created=_now(),
        )
