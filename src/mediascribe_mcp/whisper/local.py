"""Local whisper backend: runs the worker in a subprocess with a hard timeout."""

import json
import os
import signal
import subprocess
import sys
import threading
from collections.abc import Sequence
from pathlib import Path
from typing import Any, Literal

from ..captions import Segment
from ..errors import NotAvailableError, TimeoutExceededError
from ..logging_setup import logger
from .base import WhisperResult

WORKER_CMD = (sys.executable, "-m", "mediascribe_mcp.whisper.worker")

# Subprocesses currently inside communicate_or_kill (Whisper worker, ffmpeg,
# ffprobe), so a signal handler can kill their process groups on shutdown.
_ACTIVE: set["subprocess.Popen[Any]"] = set()
_ACTIVE_LOCK = threading.Lock()


def kill_group(proc: "subprocess.Popen[Any]") -> None:
    """Kill the process and everything it spawned (it leads its own session)."""
    try:
        os.killpg(proc.pid, signal.SIGKILL)
    except (ProcessLookupError, PermissionError):
        proc.kill()


def communicate_or_kill(
    proc: "subprocess.Popen[Any]", data: str | bytes | None, timeout_s: float
) -> tuple[Any, Any]:
    """communicate() that never leaves the process group running.

    On timeout, cancellation or any other BaseException the whole group is killed
    and reaped before the exception propagates. While it runs, ``proc`` is
    registered for ``kill_active_groups``.
    """
    with _ACTIVE_LOCK:
        _ACTIVE.add(proc)
    try:
        return proc.communicate(data, timeout=timeout_s)
    except BaseException:
        # Kill the group even if the leader already exited: a child may still hold
        # the pipes. killpg on an empty group is harmless (handled in kill_group).
        kill_group(proc)
        proc.wait()
        raise
    finally:
        with _ACTIVE_LOCK:
            _ACTIVE.discard(proc)
        for stream in (proc.stdin, proc.stdout, proc.stderr):
            if stream is not None:
                stream.close()


def kill_active_groups() -> int:
    """Kill the process groups of all registered subprocesses; returns how many.

    Safe to call from a signal handler: it never blocks for long on the lock.
    """
    if not _ACTIVE_LOCK.acquire(timeout=1):
        return 0
    try:
        procs = list(_ACTIVE)
    finally:
        _ACTIVE_LOCK.release()
    for proc in procs:
        kill_group(proc)
    return len(procs)


def parse_segments(items: list[dict[str, Any]]) -> list[Segment]:
    out: list[Segment] = []
    for item in items:
        text = str(item.get("text", "")).strip()
        if text:
            out.append(Segment(start=float(item["start"]), text=text))
    return out


class LocalBackend:
    """Transcribes through `python -m mediascribe_mcp.whisper.worker`.

    `cmd` overrides the worker command (tests, custom launchers); it must read the
    JSON request on stdin and print one JSON result on stdout.
    """

    def __init__(
        self,
        engine: Literal["mlx", "faster"],
        model: str,
        device: str,
        compute: str,
        cmd: Sequence[str] | None = None,
    ) -> None:
        self.name: str = engine
        self.engine = engine
        self.model = model
        self.device = device
        self.compute = compute
        self._cmd = list(cmd) if cmd is not None else list(WORKER_CMD)

    def transcribe(
        self, audio: Path, lang: str, timeout_s: int, model: str | None = None
    ) -> WhisperResult:
        """``model`` overrides the default; the caller has checked it against the allowlist."""
        request = json.dumps(
            {
                "engine": self.engine,
                "model": model or self.model,
                "device": self.device,
                "compute": self.compute,
                "audio": str(audio),
                "lang": lang,
            }
        )
        proc = subprocess.Popen(
            self._cmd,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            start_new_session=True,
        )
        try:
            stdout, stderr = communicate_or_kill(proc, request, timeout_s)
        except subprocess.TimeoutExpired:
            raise TimeoutExceededError(
                f"Local transcription exceeded the {timeout_s}s limit"
            ) from None
        if proc.returncode != 0:
            logger.error("whisper worker exited with %s: %s", proc.returncode, stderr[-1000:])
            raise NotAvailableError("Local transcription failed")
        try:
            data = json.loads(stdout)
            return WhisperResult(
                segments=parse_segments(data["segments"]),
                language=str(data.get("language") or lang),
                source=str(data["source"]),
            )
        except (ValueError, KeyError, TypeError, AttributeError):
            logger.error("whisper worker returned malformed output")
            raise NotAvailableError("Local transcription failed") from None
