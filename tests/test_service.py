import shutil
import sys
import threading
import time
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest

from mediascribe_mcp import service as service_mod
from mediascribe_mcp.captions import Segment
from mediascribe_mcp.config import Settings, load_settings
from mediascribe_mcp.errors import (
    FeatureDisabledError,
    InternalError,
    InvalidArgumentError,
    LimitExceededError,
    NotAvailableError,
    PathNotAllowedError,
    TimeoutExceededError,
    UserFacingError,
)
from mediascribe_mcp.jobs import InternalError as JobsInternalError
from mediascribe_mcp.jobs import WorkQueue
from mediascribe_mcp.service import TranscriptService
from mediascribe_mcp.store import TranscriptStore
from mediascribe_mcp.urls import video_ref
from mediascribe_mcp.whisper import WhisperResult
from mediascribe_mcp.youtube import CaptionResult, VideoMeta

VID = "dQw4w9WgXcQ"
REF = video_ref(VID)
WAIT = 5.0


def meta(**kw: Any) -> VideoMeta:
    base: dict[str, Any] = dict(
        video_id=VID,
        title="Title",
        channel="Channel",
        published="2024-01-01",
        duration_s=600,
        live_status="not_live",
        original_language="en",
    )
    base.update(kw)
    return VideoMeta(**base)


class FakeYT:
    def __init__(self, m: VideoMeta | None = None, captions: CaptionResult | None = None) -> None:
        self.meta = m or meta()
        self.captions = captions
        self.meta_calls = 0
        self.caption_calls = 0
        self.downloads: list[Path] = []
        self._lock = threading.Lock()

    def video_meta(self, ref: Any) -> tuple[VideoMeta, dict[str, Any]]:
        with self._lock:
            self.meta_calls += 1
        return self.meta, {}

    def fetch_captions(
        self, ref: Any, lang: str, m: VideoMeta, info: dict[str, Any]
    ) -> CaptionResult | None:
        self.caption_calls += 1
        return self.captions

    def download_audio(self, ref: Any, dest_dir: Path, max_duration_s: int) -> Path:
        assert max_duration_s == 240 * 60
        wav = dest_dir / "audio.wav"
        wav.write_bytes(b"RIFF")
        self.downloads.append(wav)
        return wav


class FakeBackend:
    name = "fake"
    model = "tiny"

    def __init__(self, gate: threading.Event | None = None) -> None:
        self.calls: list[tuple[Path, str, int]] = []
        self.models: list[str | None] = []
        self.entered = threading.Event()
        self._gate = gate

    def transcribe(
        self, audio: Path, lang: str, timeout_s: int, model: str | None = None
    ) -> WhisperResult:
        assert audio.is_file()
        self.calls.append((audio, lang, timeout_s))
        self.models.append(model)
        self.entered.set()
        if self._gate is not None:
            assert self._gate.wait(WAIT)
        return WhisperResult(
            segments=[Segment(0.0, "spoken words")],
            language="en" if lang == "auto" else lang,
            source=f"whisper-fake/{model or self.model}",
        )


CAPTIONS = CaptionResult([Segment(1.0, "caption text")], "en", "youtube-captions-manual")


@pytest.fixture
def queue() -> Iterator[WorkQueue]:
    q = WorkQueue(1)
    yield q
    q.shutdown(wait=False)


@pytest.fixture
def store(tmp_path: Path) -> TranscriptStore:
    return TranscriptStore(tmp_path / "cache", max_mb=100, ttl_days=30)


def settings(**env: str) -> Settings:
    return load_settings(env={f"MEDIASCRIBE_{k.upper()}": v for k, v in env.items()})


def make_service(
    store: TranscriptStore,
    queue: WorkQueue,
    yt: FakeYT | None = None,
    backend: FakeBackend | None = None,
    no_backend: bool = False,
    cfg: Settings | None = None,
) -> TranscriptService:
    return TranscriptService(
        cfg or settings(),
        yt or FakeYT(),  # type: ignore[arg-type]
        store,
        None if no_backend else (backend or FakeBackend()),
        queue,
    )


def block_queue(queue: WorkQueue) -> threading.Event:
    gate = threading.Event()
    started = threading.Event()

    def blocker() -> None:
        started.set()
        gate.wait(WAIT)

    queue.run("blocker", blocker)
    assert started.wait(WAIT)
    return gate


def call_in_thread(fn: Any) -> tuple[threading.Thread, dict[str, Any]]:
    out: dict[str, Any] = {}

    def target() -> None:
        try:
            out["value"] = fn()
        except BaseException as e:  # noqa: B036 - surfaced to the test
            out["error"] = e

    th = threading.Thread(target=target, daemon=True)
    th.start()
    return th, out


def test_internal_error_lives_in_errors() -> None:
    assert JobsInternalError is InternalError
    assert InternalError().code == "internal"


def test_captions_first_outside_queue(store: TranscriptStore, queue: WorkQueue) -> None:
    svc = make_service(store, queue, yt=FakeYT(captions=CAPTIONS))
    gate = block_queue(queue)
    try:
        th, out = call_in_thread(lambda: svc.get(REF, "auto", "auto"))
        th.join(2)
        assert not th.is_alive()
        assert out["value"].source == "youtube-captions-manual"
        assert out["value"].plain_text == "caption text"
        assert store.best(VID) is not None
    finally:
        gate.set()


def test_cache_hit_outside_queue(store: TranscriptStore, queue: WorkQueue) -> None:
    yt = FakeYT()
    backend = FakeBackend()
    svc = make_service(store, queue, yt=yt, backend=backend)
    first = svc.get(REF, "whisper", "auto")
    gate = block_queue(queue)
    try:
        th, out = call_in_thread(lambda: svc.get(REF, "whisper", "auto"))
        th.join(2)
        assert not th.is_alive()
        assert out["value"] == first
        assert len(backend.calls) == 1
        assert yt.meta_calls == 1
    finally:
        gate.set()


def test_peek_is_cache_only(store: TranscriptStore, queue: WorkQueue) -> None:
    yt = FakeYT(captions=CAPTIONS)
    svc = make_service(store, queue, yt=yt)
    assert svc.peek(REF, "auto", "auto") is None
    assert yt.meta_calls == 0
    svc.get(REF, "auto", "auto")
    assert svc.peek(REF, "captions", "en") is not None


def test_captions_mode_without_captions(store: TranscriptStore, queue: WorkQueue) -> None:
    backend = FakeBackend()
    svc = make_service(store, queue, backend=backend)
    with pytest.raises(NotAvailableError, match="no captions"):
        svc.get(REF, "captions", "auto")
    assert backend.calls == []


def test_whisper_mode_skips_captions(store: TranscriptStore, queue: WorkQueue) -> None:
    yt = FakeYT(captions=CAPTIONS)
    svc = make_service(store, queue, yt=yt)
    t = svc.get(REF, "whisper", "auto")
    assert yt.caption_calls == 0
    assert t.source.startswith("whisper-")


def test_whisper_fallback(store: TranscriptStore, queue: WorkQueue) -> None:
    yt = FakeYT()
    backend = FakeBackend()
    svc = make_service(store, queue, yt=yt, backend=backend)
    t = svc.get(REF, "auto", "auto")
    assert t.source.startswith("whisper-")
    assert t.plain_text == "spoken words"
    assert t.timed_text == "[0:00] spoken words"
    assert t.language == "en"
    assert t.url == f"https://www.youtube.com/watch?v={VID}"
    assert (t.title, t.channel, t.duration_s) == ("Title", "Channel", 600)
    assert backend.calls[0][2] == 120 * 60
    # audio downloaded into the store's work dir and cleaned up afterwards
    assert yt.downloads[0].is_relative_to(store.work_dir())
    assert not yt.downloads[0].exists()
    assert store.get(VID, "whisper", "en") == t


def test_whisper_explicit_lang_is_cache_key(store: TranscriptStore, queue: WorkQueue) -> None:
    backend = FakeBackend()
    svc = make_service(store, queue, backend=backend)
    svc.get(REF, "whisper", "de")
    assert backend.calls[0][1] == "de"
    svc.get(REF, "whisper", "de")
    assert len(backend.calls) == 1


def test_live_rejected(store: TranscriptStore, queue: WorkQueue) -> None:
    yt = FakeYT(meta(live_status="is_live"))
    svc = make_service(store, queue, yt=yt)
    with pytest.raises(NotAvailableError, match="Live streams"):
        svc.get(REF, "auto", "auto")
    assert yt.downloads == []


def test_unknown_duration_rejected(store: TranscriptStore, queue: WorkQueue) -> None:
    yt = FakeYT(meta(duration_s=None))
    svc = make_service(store, queue, yt=yt)
    with pytest.raises(NotAvailableError, match="Unknown duration"):
        svc.get(REF, "whisper", "auto")
    assert yt.downloads == []


def test_duration_limit(store: TranscriptStore, queue: WorkQueue) -> None:
    yt = FakeYT(meta(duration_s=241 * 60))
    svc = make_service(store, queue, yt=yt)
    with pytest.raises(LimitExceededError):
        svc.get(REF, "auto", "auto")
    assert yt.downloads == []
    yt.meta = meta(duration_s=240 * 60)
    assert svc.get(REF, "auto", "auto").source.startswith("whisper-")


def test_no_backend(store: TranscriptStore, queue: WorkQueue) -> None:
    svc = make_service(store, queue, no_backend=True)
    with pytest.raises(FeatureDisabledError):
        svc.get(REF, "auto", "auto")


def test_auto_and_whisper_share_run(store: TranscriptStore, queue: WorkQueue) -> None:
    gate = threading.Event()
    yt = FakeYT()
    backend = FakeBackend(gate)
    svc = make_service(store, queue, yt=yt, backend=backend)
    th_a, out_a = call_in_thread(lambda: svc.get(REF, "auto", "auto"))
    assert backend.entered.wait(WAIT)
    th_b, out_b = call_in_thread(lambda: svc.get(REF, "whisper", "auto"))
    deadline = time.monotonic() + WAIT
    while yt.meta_calls < 2 and time.monotonic() < deadline:
        time.sleep(0.005)
    gate.set()
    th_a.join(WAIT)
    th_b.join(WAIT)
    assert "error" not in out_a and "error" not in out_b
    assert len(backend.calls) == 1
    assert out_a["value"] == out_b["value"]


def test_progress_stages(store: TranscriptStore, queue: WorkQueue) -> None:
    stages: list[str] = []
    svc = make_service(store, queue)
    svc.get(REF, "auto", "auto", progress=stages.append)
    assert stages == ["captions", "downloading audio", "transcribing"]


def test_empty_whisper_result_not_cached(store: TranscriptStore, queue: WorkQueue) -> None:
    class Silent(FakeBackend):
        def transcribe(
            self, audio: Path, lang: str, timeout_s: int, model: str | None = None
        ) -> WhisperResult:
            return WhisperResult([], "en", "whisper-fake/tiny")

    svc = make_service(store, queue, backend=Silent())
    with pytest.raises(NotAvailableError):
        svc.get(REF, "auto", "auto")
    assert store.count() == 0


def test_invalid_detected_language_normalised(store: TranscriptStore, queue: WorkQueue) -> None:
    class Verbose(FakeBackend):
        def transcribe(
            self, audio: Path, lang: str, timeout_s: int, model: str | None = None
        ) -> WhisperResult:
            return WhisperResult([Segment(0.0, "x")], "english", "whisper-remote/whisper-1")

    svc = make_service(store, queue, backend=Verbose())
    assert svc.get(REF, "auto", "auto").language == "und"


def test_leaf_error_has_no_transcript_text(store: TranscriptStore, queue: WorkQueue) -> None:
    class Broken(FakeBackend):
        def transcribe(
            self, audio: Path, lang: str, timeout_s: int, model: str | None = None
        ) -> WhisperResult:
            raise RuntimeError("secret transcript words")

    svc = make_service(store, queue, backend=Broken())
    with pytest.raises(UserFacingError) as info:
        svc.get(REF, "auto", "auto")
    assert "secret" not in str(info.value)


# --- local files ---------------------------------------------------------------


@pytest.fixture
def media(tmp_path: Path) -> Path:
    d = tmp_path / "media"
    d.mkdir()
    return d


class FakeTools:
    def __init__(self, duration: str | None = "120.0", have_probe: bool = True) -> None:
        self.cmds: list[list[str]] = []
        self.duration = duration
        self.have_probe = have_probe

    def which(self, name: str) -> str | None:
        if name == "ffprobe" and not self.have_probe:
            return None
        return f"/usr/bin/{name}"

    def run(self, cmd: list[str], timeout_s: float) -> tuple[int, str, str]:
        self.cmds.append(cmd)
        if cmd[0] == "ffprobe":
            return (0, f"{self.duration}\n", "") if self.duration else (1, "", "bad")
        Path(cmd[-1]).write_bytes(b"RIFF")
        return 0, "", ""


@pytest.fixture
def tools(monkeypatch: pytest.MonkeyPatch) -> FakeTools:
    fake = FakeTools()
    monkeypatch.setattr(service_mod, "_which", fake.which)
    monkeypatch.setattr(service_mod, "_run_tool", fake.run)
    return fake


def file_service(
    store: TranscriptStore, queue: WorkQueue, media: Path, backend: FakeBackend | None = None
) -> TranscriptService:
    return make_service(store, queue, backend=backend, cfg=settings(media_dirs=str(media)))


def test_transcribe_file_outside_media_dirs(
    store: TranscriptStore, queue: WorkQueue, media: Path, tmp_path: Path, tools: FakeTools
) -> None:
    outside = tmp_path / "outside"
    outside.mkdir()
    target = outside / "talk.mp3"
    target.write_bytes(b"x")
    link = media / "link.mp3"
    link.symlink_to(target)
    svc = file_service(store, queue, media)
    for p in (str(target), str(link), str(media / ".." / "outside" / "talk.mp3")):
        with pytest.raises(PathNotAllowedError):
            svc.transcribe_file(p, "auto")
    # outside the allowlist: refused before existence is revealed
    with pytest.raises(PathNotAllowedError):
        svc.transcribe_file(str(outside / "missing.mp3"), "auto")
    assert tools.cmds == []


def test_transcribe_file_missing(
    store: TranscriptStore, queue: WorkQueue, media: Path, tools: FakeTools
) -> None:
    svc = file_service(store, queue, media)
    with pytest.raises(NotAvailableError, match="File not found"):
        svc.transcribe_file(str(media / "missing.mp3"), "auto")
    (media / "dir.mp3").mkdir()
    with pytest.raises(NotAvailableError, match="File not found"):
        svc.transcribe_file(str(media / "dir.mp3"), "auto")


def test_transcribe_file_bad_extension(
    store: TranscriptStore, queue: WorkQueue, media: Path, tools: FakeTools
) -> None:
    f = media / "list.m3u8"
    f.write_text("#EXTM3U\n")
    svc = file_service(store, queue, media)
    with pytest.raises(PathNotAllowedError):
        svc.transcribe_file(str(f), "auto")


def test_transcribe_file_disabled(store: TranscriptStore, queue: WorkQueue, media: Path) -> None:
    f = media / "a.mp3"
    f.write_bytes(b"x")
    svc = make_service(store, queue)
    with pytest.raises(FeatureDisabledError):
        svc.transcribe_file(str(f), "auto")


def test_ffmpeg_args(
    store: TranscriptStore, queue: WorkQueue, media: Path, tools: FakeTools
) -> None:
    f = media / "Talk.MP3"
    f.write_bytes(b"x")
    backend = FakeBackend()
    svc = file_service(store, queue, media, backend=backend)
    stages: list[str] = []
    t = svc.transcribe_file(str(f), "auto", progress=stages.append)
    ffmpeg = next(c for c in tools.cmds if c[0] == "ffmpeg")
    i = ffmpeg.index("-protocol_whitelist")
    assert ffmpeg[i + 1] == "file,pipe"
    assert ffmpeg[:3] == ["ffmpeg", "-nostdin", "-y"]
    assert ffmpeg[ffmpeg.index("-i") + 1] == str(f.resolve())
    assert ffmpeg[-6:-1] == ["-ar", "16000", "-ac", "1", "-vn"]
    assert Path(ffmpeg[-1]).is_relative_to(store.work_dir())
    probe = next(c for c in tools.cmds if c[0] == "ffprobe")
    assert "file,pipe" in probe
    assert t.video_id.startswith("file-") and len(t.video_id) == 17
    assert t.source.startswith("whisper-")
    assert t.duration_s == 120
    assert stages == ["converting audio", "transcribing"]
    # second call: cache hit, no new run
    assert svc.transcribe_file(str(f), "auto") == t
    assert len(backend.calls) == 1


def test_transcribe_file_duration_limit(
    store: TranscriptStore, queue: WorkQueue, media: Path, tools: FakeTools
) -> None:
    tools.duration = str(241 * 60)
    f = media / "long.wav"
    f.write_bytes(b"x")
    backend = FakeBackend()
    svc = file_service(store, queue, media, backend=backend)
    with pytest.raises(LimitExceededError):
        svc.transcribe_file(str(f), "auto")
    assert backend.calls == []
    assert all(c[0] != "ffmpeg" for c in tools.cmds)


def test_transcribe_file_without_ffprobe(
    store: TranscriptStore, queue: WorkQueue, media: Path, tools: FakeTools
) -> None:
    tools.have_probe = False
    f = media / "a.ogg"
    f.write_bytes(b"x")
    svc = file_service(store, queue, media)
    t = svc.transcribe_file(str(f), "auto")
    assert t.duration_s is None
    assert [c[0] for c in tools.cmds] == ["ffmpeg"]


def test_transcribe_file_unreadable_media(
    store: TranscriptStore, queue: WorkQueue, media: Path, tools: FakeTools
) -> None:
    tools.duration = None  # ffprobe fails
    f = media / "a.mp4"
    f.write_bytes(b"x")
    svc = file_service(store, queue, media)
    with pytest.raises(NotAvailableError):
        svc.transcribe_file(str(f), "auto")


def test_run_tool_captures_output() -> None:
    code, out, err = service_mod._run_tool(
        [sys.executable, "-c", "import sys; print('out'); print('err', file=sys.stderr)"], 30
    )
    assert (code, out.strip(), err.strip()) == (0, "out", "err")


def test_run_tool_stdin_is_devnull() -> None:
    code, out, _ = service_mod._run_tool(
        [sys.executable, "-c", "import sys; print(repr(sys.stdin.read()))"], 30
    )
    assert (code, out.strip()) == (0, "''")


def test_run_tool_timeout() -> None:
    with pytest.raises(TimeoutExceededError):
        service_mod._run_tool([sys.executable, "-c", "import time; time.sleep(30)"], 0.5)


def test_run_tool_missing_binary() -> None:
    with pytest.raises(FeatureDisabledError):
        service_mod._run_tool(["definitely-not-a-binary-mediascribe"], 5)


def test_queue_key_uses_normalised_lang(store: TranscriptStore, queue: WorkQueue) -> None:
    keys: list[str] = []
    real_run = queue.run

    def spy(key: str, fn: Any) -> Any:
        keys.append(key)
        return real_run(key, fn)

    queue.run = spy  # type: ignore[method-assign]
    backend = FakeBackend()
    svc = make_service(store, queue, backend=backend)
    svc.get(REF, "whisper", "EN")
    svc.get(REF, "whisper", "en")
    assert keys == [f"{VID}|whisper|en|tiny"]
    assert backend.calls[0][1] == "en"
    assert len(backend.calls) == 1


def test_file_queue_key_uses_normalised_lang(
    store: TranscriptStore, queue: WorkQueue, media: Path, tools: FakeTools
) -> None:
    keys: list[str] = []
    real_run = queue.run

    def spy(key: str, fn: Any) -> Any:
        keys.append(key)
        return real_run(key, fn)

    queue.run = spy  # type: ignore[method-assign]
    f = media / "a.mp3"
    f.write_bytes(b"x")
    svc = file_service(store, queue, media)
    svc.transcribe_file(str(f), "PL")
    assert keys[0].endswith("|whisper|pl|tiny")


def test_format_whitelist_args(
    store: TranscriptStore, queue: WorkQueue, media: Path, tools: FakeTools
) -> None:
    f = media / "a.webm"
    f.write_bytes(b"x")
    file_service(store, queue, media).transcribe_file(str(f), "auto")
    for cmd in tools.cmds:
        i = cmd.index("-format_whitelist")
        assert cmd[i + 1] == "mp3,mov,wav,matroska,ogg,flac,aac"
        assert i < cmd.index("-i") if "-i" in cmd else True
    assert {c[0] for c in tools.cmds} == {"ffmpeg", "ffprobe"}


needs_ffmpeg = pytest.mark.skipif(shutil.which("ffmpeg") is None, reason="ffmpeg is not installed")


@needs_ffmpeg
def test_real_ffmpeg_refuses_concat_renamed_to_wav(tmp_path: Path) -> None:
    good = tmp_path / "good.wav"
    code, _, _ = service_mod._run_tool(
        ["ffmpeg", "-nostdin", "-y", "-f", "lavfi", "-i", "sine=d=1", str(good)], 60
    )
    assert code == 0
    TranscriptService._convert(good, tmp_path / "ok.wav")
    assert (tmp_path / "ok.wav").is_file()
    trick = tmp_path / "trick.wav"
    trick.write_text(
        "ffconcat version 1.0\nfile good.wav\n"
    )  # relative: allowed by concat safe mode
    with pytest.raises(NotAvailableError):
        TranscriptService._convert(trick, tmp_path / "bad.wav")


def test_start_returns_future_for_cache_and_whisper(
    store: TranscriptStore, queue: WorkQueue
) -> None:
    gate = threading.Event()
    svc = make_service(store, queue, backend=FakeBackend(gate))
    fut = svc.start(REF, "whisper", "auto")
    assert not fut.done()  # the Whisper leaf is still waiting: start did not block
    gate.set()
    assert fut.result(WAIT).plain_text == "spoken words"
    hit = svc.start(REF, "auto", "auto")
    assert hit.done() and hit.result().source == "whisper-fake/tiny"


def test_start_file_returns_future(
    store: TranscriptStore, queue: WorkQueue, media: Path, tools: FakeTools
) -> None:
    f = media / "talk.mp3"
    f.write_bytes(b"ID3")
    fut = file_service(store, queue, media).start_file(str(f), "auto")
    assert fut.result(WAIT).title == "talk.mp3"


# --- per-request Whisper model ------------------------------------------------


def model_service(
    store: TranscriptStore,
    queue: WorkQueue,
    yt: FakeYT | None = None,
    backend: FakeBackend | None = None,
    **env: str,
) -> TranscriptService:
    cfg = settings(whisper_models="small, medium,small", **env)
    return make_service(store, queue, yt=yt, backend=backend, cfg=cfg)


def test_allowed_models(store: TranscriptStore, queue: WorkQueue) -> None:
    svc = model_service(store, queue)
    assert svc.allowed_models == ["tiny", "small", "medium"]
    assert make_service(store, queue).allowed_models == ["tiny"]
    assert make_service(store, queue, no_backend=True).allowed_models == []


@pytest.mark.parametrize("bad", ["large-v3", "openai/whisper-large-v3", "../x", "TINY"])
def test_unknown_model_rejected(store: TranscriptStore, queue: WorkQueue, bad: str) -> None:
    backend = FakeBackend()
    svc = model_service(store, queue, backend=backend)
    with pytest.raises(InvalidArgumentError) as info:
        svc.get(REF, "whisper", "auto", model=bad)
    assert info.value.code == "invalid_argument"
    assert "tiny, small, medium" in info.value.message
    assert backend.calls == []


def test_model_without_backend_disabled(store: TranscriptStore, queue: WorkQueue) -> None:
    svc = make_service(store, queue, no_backend=True)
    with pytest.raises(FeatureDisabledError):
        svc.get(REF, "auto", "auto", model="tiny")


def test_model_passed_to_backend_and_recorded(store: TranscriptStore, queue: WorkQueue) -> None:
    backend = FakeBackend()
    svc = model_service(store, queue, backend=backend)
    t = svc.get(REF, "whisper", "en", model="small")
    assert backend.models == ["small"]
    assert t.source == "whisper-fake/small"


def test_cached_whisper_of_other_model_not_reused(store: TranscriptStore, queue: WorkQueue) -> None:
    backend = FakeBackend()
    svc = model_service(store, queue, backend=backend)
    svc.get(REF, "whisper", "en")  # default model
    assert backend.models == [None]
    # Explicit other model: the cached default-model result does not count.
    assert svc.peek(REF, "whisper", "en", model="small") is None
    assert svc.get(REF, "whisper", "en", model="small").source == "whisper-fake/small"
    assert backend.models == [None, "small"]
    # Same model again: cache hit.
    svc.get(REF, "whisper", "en", model="small")
    assert len(backend.models) == 2
    # Model omitted: any cached Whisper result is fine.
    assert svc.get(REF, "auto", "en").source == "whisper-fake/small"
    assert len(backend.models) == 2
    # Explicit default model matches a result recorded with it.
    svc.get(REF, "whisper", "en", model="tiny")
    assert backend.models[-1] == "tiny"
    svc.get(REF, "whisper", "en", model="tiny")
    assert len(backend.models) == 3


def test_captions_satisfy_explicit_model(store: TranscriptStore, queue: WorkQueue) -> None:
    backend = FakeBackend()
    svc = model_service(store, queue, yt=FakeYT(captions=CAPTIONS), backend=backend)
    t = svc.get(REF, "auto", "auto", model="medium")
    assert t.source == "youtube-captions-manual" and backend.calls == []


def test_queue_key_includes_model(store: TranscriptStore, queue: WorkQueue) -> None:
    keys: list[str] = []
    real_run = queue.run

    def spy(key: str, fn: Any) -> Any:
        keys.append(key)
        return real_run(key, fn)

    queue.run = spy  # type: ignore[method-assign]
    svc = model_service(store, queue)
    svc.get(REF, "whisper", "en")
    svc.get(REF, "whisper", "en", model="medium")
    assert keys == [f"{VID}|whisper|en|tiny", f"{VID}|whisper|en|medium"]


def test_file_model(
    store: TranscriptStore, queue: WorkQueue, media: Path, tools: FakeTools
) -> None:
    f = media / "a.mp3"
    f.write_bytes(b"x")
    backend = FakeBackend()
    cfg = settings(media_dirs=str(media), whisper_models="small")
    svc = make_service(store, queue, backend=backend, cfg=cfg)
    assert svc.transcribe_file(str(f), "en").source == "whisper-fake/tiny"
    assert svc.transcribe_file(str(f), "en", model="small").source == "whisper-fake/small"
    svc.transcribe_file(str(f), "en", model="small")
    assert backend.models == [None, "small"]
    with pytest.raises(InvalidArgumentError):
        svc.transcribe_file(str(f), "en", model="large-v3")
