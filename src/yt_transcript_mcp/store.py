"""On-disk transcript cache with TTL and size limit, plus the audio work directory.

Layout::

    root/transcripts/<video_id>/<kind>.<lang>.json   kind in {manual, auto, whisper}
    root/work/<pid>-<random>/                        per-process scratch space for audio

Several server processes may share one ``root`` (e.g. two stdio clients using
the default cache dir): each gets its own work directory, and at start-up only
stale sibling directories are removed (owner pid gone, or nothing in them
touched for longer than ``stale_after_s``).

Both ``video_id`` and ``lang`` end up in file names, so every public method
validates them (``InvalidUrlError`` otherwise). ``lang`` is lower-cased for the
file name; ``Transcript.language`` keeps its original spelling.
"""

from __future__ import annotations

import atexit
import json
import os
import re
import secrets
import shutil
import tempfile
import threading
import time
from dataclasses import asdict, dataclass, fields
from pathlib import Path
from typing import Any, Literal

from .errors import InvalidUrlError
from .logging_setup import logger
from .urls import VIDEO_ID_PATTERN

TRANSCRIPT_ID_RE = re.compile(rf"^({VIDEO_ID_PATTERN}|file-[0-9a-f]{{12}})$")
# Same pattern as the MCP tools' `lang` argument.
LANG_RE = re.compile(r"^(auto|[a-zA-Z]{2,3}(-[A-Za-z0-9]{2,8}){0,2})$")

Kind = Literal["manual", "auto", "whisper"]
_MODE_KINDS: dict[str, tuple[Kind, ...]] = {
    "whisper": ("whisper",),
    "captions": ("manual", "auto"),
    "auto": ("manual", "auto", "whisper"),
}
_TMP_PREFIX = ".tmp-"
_WORK_RE = re.compile(r"^(\d+)-[0-9a-f]{8,}$")
DEFAULT_STALE_AFTER_S = 3 * 3600


@dataclass
class Transcript:
    video_id: str
    url: str
    title: str
    channel: str | None
    published: str | None
    duration_s: int | None
    language: str
    source: str
    plain_text: str
    timed_text: str
    created: str

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: Any) -> Transcript:
        """Strict decoding; raises ``ValueError`` on anything malformed."""
        if not isinstance(data, dict):
            raise ValueError("transcript must be an object")
        values: dict[str, Any] = {}
        for f in fields(cls):
            value = data.get(f.name)
            if f.name in ("channel", "published"):
                ok = value is None or isinstance(value, str)
            elif f.name == "duration_s":
                ok = value is None or (isinstance(value, int) and not isinstance(value, bool))
            else:
                ok = isinstance(value, str)
            if not ok:
                raise ValueError(f"invalid field {f.name!r}")
            values[f.name] = value
        return cls(**values)


def kind_of(source: str) -> Kind:
    """Map ``Transcript.source`` to the cache kind."""
    if source == "youtube-captions-manual":
        return "manual"
    if source == "youtube-captions-auto":
        return "auto"
    if source.startswith("whisper-"):
        return "whisper"
    raise ValueError(f"unknown transcript source: {source!r}")


def check_id(video_id: str) -> str:
    if not isinstance(video_id, str) or not TRANSCRIPT_ID_RE.fullmatch(video_id):
        raise InvalidUrlError("Invalid transcript id")
    return video_id


def check_lang(lang: str) -> str:
    """Validate a language key and return it lower-cased."""
    if not isinstance(lang, str) or not LANG_RE.fullmatch(lang):
        raise InvalidUrlError("Invalid language code")
    return lang.lower()


class TranscriptStore:
    """Thread-safe: writes and pruning are serialised; reads tolerate concurrent pruning.

    Audio scratch space lives in ``root/work/<pid>-<random>``, private to this
    store. At start-up sibling work directories are removed only when they are
    stale: the owning pid no longer exists, or nothing inside has been modified
    for ``stale_after_s`` seconds (that also covers pid reuse, e.g. every
    container's server is pid 1). The server passes the Whisper timeout plus a
    margin, so an in-flight download or transcription of another process
    sharing ``root`` is never removed. The own directory is removed at exit.
    Expired entries are pruned at start-up, on every ``put``, and skipped by
    ``get`` in between.
    """

    def __init__(
        self,
        root: Path,
        max_mb: int,
        ttl_days: int,
        stale_after_s: int = DEFAULT_STALE_AFTER_S,
    ) -> None:
        self._root = root
        self._dir = root / "transcripts"
        self._work_root = root / "work"
        self._work = self._work_root / f"{os.getpid()}-{secrets.token_hex(4)}"
        self._max_bytes = max_mb * 1024 * 1024
        self._ttl_s = ttl_days * 86400
        self._lock = threading.RLock()
        self._dir.mkdir(parents=True, exist_ok=True)
        self._work_root.mkdir(parents=True, exist_ok=True)
        remove_stale_work_dirs(self._work_root, stale_after_s)
        self._work.mkdir()
        atexit.register(shutil.rmtree, self._work, ignore_errors=True)
        self.prune()

    def work_dir(self) -> Path:
        """This process's scratch directory for audio, on the cache volume (not /tmp)."""
        self._work.mkdir(parents=True, exist_ok=True)
        return self._work

    def put(self, t: Transcript) -> None:
        vid = check_id(t.video_id)
        lang = check_lang(t.language)
        if lang == "auto":
            raise InvalidUrlError("Invalid language code")
        kind = kind_of(t.source)
        target_dir = self._dir / vid
        payload = json.dumps(t.to_dict(), ensure_ascii=False)
        with self._lock:
            target_dir.mkdir(parents=True, exist_ok=True)
            fd, tmp_name = tempfile.mkstemp(dir=target_dir, prefix=_TMP_PREFIX, suffix=".json")
            try:
                with os.fdopen(fd, "w", encoding="utf-8") as fh:
                    fh.write(payload)
                    fh.flush()
                    os.fsync(fh.fileno())
                os.replace(tmp_name, target_dir / f"{kind}.{lang}.json")
            except BaseException:
                Path(tmp_name).unlink(missing_ok=True)
                raise
            self.prune()

    def get(self, video_id: str, mode: str, lang: str) -> Transcript | None:
        vid = check_id(video_id)
        key = check_lang(lang)
        kinds = _MODE_KINDS.get(mode)
        if kinds is None:
            raise ValueError(f"unknown mode: {mode!r}")
        folder = self._dir / vid
        for kind in kinds:
            if key == "auto":
                candidates = sorted(folder.glob(f"{kind}.*.json"), key=_mtime_or_zero, reverse=True)
            else:
                candidates = [folder / f"{kind}.{key}.json"]
            for path in candidates:
                found = self._load(path, self._ttl_s)
                if found is not None:
                    return found
        return None

    def best(self, video_id: str) -> Transcript | None:
        return self.get(video_id, "auto", "auto")

    def count(self) -> int:
        return count_entries(self._root)

    def prune(self) -> int:
        """Drop entries older than the TTL, then the oldest ones above the size limit."""
        removed = 0
        with self._lock:
            now = time.time()
            alive: list[tuple[float, int, Path]] = []
            for path in self._dir.glob("*/*"):
                try:
                    st = path.stat()
                except OSError:
                    continue
                if now - st.st_mtime > self._ttl_s:
                    removed += _unlink(path)
                else:
                    alive.append((st.st_mtime, st.st_size, path))
            total = sum(size for _, size, _ in alive)
            for _, size, path in sorted(alive, key=lambda item: item[0]):
                if total <= self._max_bytes:
                    break
                removed += _unlink(path)
                total -= size
            for folder in self._dir.iterdir():
                if folder.is_dir():
                    try:
                        folder.rmdir()  # only succeeds when empty
                    except OSError:
                        pass
        return removed

    @staticmethod
    def _load(path: Path, ttl_s: int) -> Transcript | None:
        try:
            if time.time() - path.stat().st_mtime > ttl_s:
                return None  # expired; the next prune removes it
            raw = path.read_text(encoding="utf-8")
        except FileNotFoundError:
            return None
        except UnicodeDecodeError:
            raw = None
        except OSError:
            logger.warning("cache entry is not readable: %s", path.name)
            return None
        try:
            if raw is None:
                raise ValueError("not UTF-8")
            return Transcript.from_dict(json.loads(raw))
        except ValueError:
            logger.warning("dropping corrupt cache entry: %s/%s", path.parent.name, path.name)
            path.unlink(missing_ok=True)
            return None


def count_entries(root: Path) -> int:
    """Number of cached transcripts under ``root``, read-only (no pruning, no work/ cleanup)."""
    folder = root / "transcripts"
    return sum(1 for p in folder.glob("*/*.json") if not p.name.startswith(_TMP_PREFIX))


def _pid_alive(pid: int) -> bool:
    if pid == os.getpid():
        return True
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except (PermissionError, OverflowError, ValueError):
        return pid > 0  # exists but belongs to someone else (or unusable: keep)
    return True


def _newest_mtime(path: Path) -> float:
    """Latest mtime of ``path`` and anything below it (0 if it vanished)."""
    newest = _mtime_or_zero(path)
    for dirpath, dirnames, filenames in os.walk(path):
        for name in (*dirnames, *filenames):
            newest = max(newest, _mtime_or_zero(Path(dirpath) / name))
    return newest


def remove_stale_work_dirs(work_root: Path, stale_after_s: float) -> int:
    """Remove work directories of other processes that are certainly finished.

    A directory is stale when its pid (``<pid>-<random>``) is not running, or
    when nothing in it changed for ``stale_after_s`` seconds. Entries that do
    not follow the naming scheme (older versions used ``work/dl-*``) are judged
    by age only.
    """
    removed = 0
    now = time.time()
    try:
        entries = list(work_root.iterdir())
    except OSError:
        return 0
    for entry in entries:
        match = _WORK_RE.fullmatch(entry.name)
        dead = match is not None and not _pid_alive(int(match.group(1)))
        if not dead and now - _newest_mtime(entry) <= stale_after_s:
            continue
        if entry.is_dir() and not entry.is_symlink():
            shutil.rmtree(entry, ignore_errors=True)
        else:
            entry.unlink(missing_ok=True)
        removed += 1
    return removed


def _mtime_or_zero(path: Path) -> float:
    try:
        return path.stat().st_mtime
    except OSError:
        return 0.0


def _unlink(path: Path) -> int:
    try:
        path.unlink()
    except FileNotFoundError:
        return 0
    except OSError:
        logger.warning("could not remove cache entry: %s", path.name)
        return 0
    return 1
