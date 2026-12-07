import os
import re
import subprocess
import sys
import time
from pathlib import Path

import pytest

from yt_transcript_mcp.errors import InvalidUrlError
from yt_transcript_mcp.store import (
    TRANSCRIPT_ID_RE,
    Transcript,
    TranscriptStore,
    kind_of,
)

VID = "dQw4w9WgXcQ"


def make(
    video_id: str = VID,
    source: str = "youtube-captions-manual",
    language: str = "en",
    text: str = "hello",
) -> Transcript:
    return Transcript(
        video_id=video_id,
        url=f"https://www.youtube.com/watch?v={video_id}",
        title="Title",
        channel="Channel",
        published="2024-01-01",
        duration_s=60,
        language=language,
        source=source,
        plain_text=text,
        timed_text=f"[00:00] {text}",
        created="2026-12-07T00:00:00+00:00",
    )


@pytest.fixture
def store(tmp_path: Path) -> TranscriptStore:
    return TranscriptStore(tmp_path, max_mb=100, ttl_days=30)


def test_roundtrip(store: TranscriptStore) -> None:
    t = make()
    store.put(t)
    assert store.get(VID, "auto", "en") == t
    assert Transcript.from_dict(t.to_dict()) == t


def test_atomic(store: TranscriptStore, tmp_path: Path) -> None:
    store.put(make())
    files = sorted(p.name for p in (tmp_path / "transcripts" / VID).iterdir())
    assert files == ["manual.en.json"]


def test_selection_rules(store: TranscriptStore) -> None:
    store.put(make(source="youtube-captions-manual"))
    store.put(make(source="whisper-mlx/large-v3-turbo"))
    got = store.get(VID, "captions", "auto")
    assert got is not None and got.source == "youtube-captions-manual"
    got = store.get(VID, "whisper", "auto")
    assert got is not None and got.source == "whisper-mlx/large-v3-turbo"
    best = store.best(VID)
    assert best is not None and best.source == "youtube-captions-manual"


def test_captions_mode_ignores_whisper(store: TranscriptStore) -> None:
    store.put(make(source="whisper-remote/whisper-1"))
    assert store.get(VID, "captions", "auto") is None
    assert store.get(VID, "auto", "auto") is not None


def test_exact_lang_and_newest_any(store: TranscriptStore, tmp_path: Path) -> None:
    store.put(make(source="youtube-captions-auto", language="en"))
    store.put(make(source="youtube-captions-auto", language="de"))
    folder = tmp_path / "transcripts" / VID
    now = time.time()
    os.utime(folder / "auto.en.json", (now - 100, now - 100))
    os.utime(folder / "auto.de.json", (now - 50, now - 50))
    got = store.get(VID, "captions", "auto")
    assert got is not None and got.language == "de"
    got = store.get(VID, "captions", "en")
    assert got is not None and got.language == "en"
    assert store.get(VID, "captions", "fr") is None


def test_lang_key_is_case_insensitive(store: TranscriptStore) -> None:
    store.put(make(language="en-US"))
    got = store.get(VID, "auto", "en-us")
    assert got is not None and got.language == "en-US"


def test_ttl(tmp_path: Path) -> None:
    store = TranscriptStore(tmp_path, max_mb=100, ttl_days=1)
    store.put(make())
    old = time.time() - 2 * 86400
    os.utime(tmp_path / "transcripts" / VID / "manual.en.json", (old, old))
    assert store.prune() == 1
    assert store.get(VID, "auto", "auto") is None
    assert not (tmp_path / "transcripts" / VID).exists()


def test_size_limit(tmp_path: Path) -> None:
    store = TranscriptStore(tmp_path, max_mb=1, ttl_days=30)
    ids = ["aaaaaaaaaaa", "bbbbbbbbbbb", "ccccccccccc"]
    now = time.time()
    for i, vid in enumerate(ids):
        store.put(make(video_id=vid, text="x" * 300_000))  # plain + timed ~ 600 KB
        stamp = now - 300 + i * 100
        os.utime(tmp_path / "transcripts" / vid / "manual.en.json", (stamp, stamp))
    assert store.count() == 1
    assert store.best("ccccccccccc") is not None


def test_rejects_bad_id(store: TranscriptStore) -> None:
    with pytest.raises(InvalidUrlError):
        store.get("../x", "auto", "auto")
    with pytest.raises(InvalidUrlError):
        store.put(make(video_id="../../etc/xx"))
    with pytest.raises(InvalidUrlError):
        store.best(VID + "\n")


def test_rejects_bad_lang(store: TranscriptStore) -> None:
    for bad in ("../en", "en/..", "e", "en\n", "toolongcode", ""):
        with pytest.raises(InvalidUrlError):
            store.get(VID, "auto", bad)
    with pytest.raises(InvalidUrlError):
        store.put(make(language="../../x"))
    with pytest.raises(InvalidUrlError):
        store.put(make(language="auto"))


def test_count(store: TranscriptStore) -> None:
    assert store.count() == 0
    store.put(make())
    store.put(make(source="whisper-faster/small"))
    store.put(make(video_id="file-0123456789ab", source="whisper-faster/small"))
    assert store.count() == 3


def test_id_regex() -> None:
    assert TRANSCRIPT_ID_RE.fullmatch(VID)
    assert TRANSCRIPT_ID_RE.fullmatch("file-0123456789ab")
    assert not TRANSCRIPT_ID_RE.fullmatch("file-0123456789AB")
    assert not TRANSCRIPT_ID_RE.fullmatch(VID + "\n")


def test_kind_of() -> None:
    assert kind_of("youtube-captions-manual") == "manual"
    assert kind_of("youtube-captions-auto") == "auto"
    assert kind_of("whisper-remote/whisper-1") == "whisper"
    with pytest.raises(ValueError):
        kind_of("other")


def test_corrupt_entry_dropped(store: TranscriptStore, tmp_path: Path) -> None:
    store.put(make())
    path = tmp_path / "transcripts" / VID / "manual.en.json"
    path.write_text("{not json", encoding="utf-8")
    assert store.get(VID, "auto", "en") is None
    assert not path.exists()


def _dead_pid() -> int:
    proc = subprocess.Popen([sys.executable, "-c", "pass"])
    proc.wait()
    return proc.pid  # reaped, so (barring immediate reuse) no longer running


def test_work_dir_is_per_process(tmp_path: Path) -> None:
    store = TranscriptStore(tmp_path, max_mb=100, ttl_days=30)
    work = store.work_dir()
    assert work.parent == tmp_path / "work"
    assert re.fullmatch(rf"{os.getpid()}-[0-9a-f]{{8}}", work.name)
    other = TranscriptStore(tmp_path, max_mb=100, ttl_days=30)
    assert other.work_dir() != work


def test_live_work_dir_survives_second_store(tmp_path: Path) -> None:
    a = TranscriptStore(tmp_path, max_mb=100, ttl_days=30)
    inflight = a.work_dir() / "dl-x" / "audio.wav"
    inflight.parent.mkdir()
    inflight.write_bytes(b"partial")
    TranscriptStore(tmp_path, max_mb=100, ttl_days=30)
    assert inflight.read_bytes() == b"partial"


def test_live_work_dir_of_other_process_survives(tmp_path: Path) -> None:
    child = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(30)"])
    try:
        theirs = tmp_path / "work" / f"{child.pid}-abcdef12" / "dl-y" / "audio.wav"
        theirs.parent.mkdir(parents=True)
        theirs.write_bytes(b"x")
        TranscriptStore(tmp_path, max_mb=100, ttl_days=30)
        assert theirs.exists()
    finally:
        child.kill()
        child.wait()


def test_stale_work_dirs_removed_at_init(tmp_path: Path) -> None:
    dead = tmp_path / "work" / f"{_dead_pid()}-0123abcd" / "dl-old" / "audio.wav"
    dead.parent.mkdir(parents=True)
    dead.write_bytes(b"x")
    # Own pid (alive) but untouched for longer than stale_after_s: e.g. pid reuse.
    old = tmp_path / "work" / f"{os.getpid()}-feedbeef"
    (old / "dl-z").mkdir(parents=True)
    legacy = tmp_path / "work" / "dl-legacy"
    legacy.mkdir()
    past = time.time() - 7200
    for p in (old / "dl-z", old, legacy):
        os.utime(p, (past, past))
    fresh_legacy = tmp_path / "work" / "dl-fresh"
    fresh_legacy.mkdir()
    store = TranscriptStore(tmp_path, max_mb=100, ttl_days=30, stale_after_s=3600)
    left = sorted(p.name for p in (tmp_path / "work").iterdir())
    assert left == sorted(["dl-fresh", store.work_dir().name])


def test_non_utf8_entry_dropped(store: TranscriptStore, tmp_path: Path) -> None:
    store.put(make())
    path = tmp_path / "transcripts" / VID / "manual.en.json"
    path.write_bytes(b"\xff\xfe\x00not utf-8")
    assert store.get(VID, "auto", "en") is None
    assert not path.exists()


def test_expired_entry_skipped_by_get(tmp_path: Path) -> None:
    store = TranscriptStore(tmp_path, max_mb=100, ttl_days=1)
    store.put(make())
    path = tmp_path / "transcripts" / VID / "manual.en.json"
    old = time.time() - 2 * 86400
    os.utime(path, (old, old))
    assert store.get(VID, "auto", "en") is None
    assert store.get(VID, "auto", "auto") is None
    assert path.exists()  # removed by the next prune, not by get


def test_prune_at_init(tmp_path: Path) -> None:
    TranscriptStore(tmp_path, max_mb=100, ttl_days=1).put(make())
    path = tmp_path / "transcripts" / VID / "manual.en.json"
    old = time.time() - 2 * 86400
    os.utime(path, (old, old))
    store = TranscriptStore(tmp_path, max_mb=100, ttl_days=1)
    assert not path.exists()
    assert store.count() == 0


def _age(root: Path, vid: str, days: float) -> None:
    stamp = time.time() - days * 86400
    for f in (root / "transcripts" / vid).iterdir():
        os.utime(f, (stamp, stamp))


def test_max_entries_removes_oldest_videos(tmp_path: Path) -> None:
    store = TranscriptStore(tmp_path, max_mb=100, ttl_days=30, max_entries=2)
    ids = ["aaaaaaaaaaa", "bbbbbbbbbbb", "ccccccccccc"]
    for i, vid in enumerate(ids):
        store.put(make(video_id=vid))
        _age(tmp_path, vid, 10 - i)
    store.prune()
    assert not (tmp_path / "transcripts" / ids[0]).exists()
    assert (tmp_path / "transcripts" / ids[1]).exists()
    assert (tmp_path / "transcripts" / ids[2]).exists()


def test_max_entries_removes_whole_video(tmp_path: Path) -> None:
    store = TranscriptStore(tmp_path, max_mb=100, ttl_days=30, max_entries=1)
    store.put(make(video_id="aaaaaaaaaaa"))
    store.put(make(video_id="aaaaaaaaaaa", language="de"))
    _age(tmp_path, "aaaaaaaaaaa", 5)
    store.put(make(video_id="bbbbbbbbbbb"))
    assert not (tmp_path / "transcripts" / "aaaaaaaaaaa").exists()
    assert store.count() == 1
