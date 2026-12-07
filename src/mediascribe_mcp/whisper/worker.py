"""Whisper worker, run as a subprocess: JSON request on stdin, JSON result on stdout.

Everything else the engines print (progress bars, verbose output) goes to stderr.
Engine packages are optional extras and are imported lazily.
"""

import json
import os
import sys
import threading
import time
from typing import Any, TextIO


def mlx_repo(model: str) -> str:
    if "/" in model:
        return model
    alias = {
        "large-v3-turbo": "mlx-community/whisper-large-v3-turbo",
        "turbo": "mlx-community/whisper-large-v3-turbo",
        "large-v3": "mlx-community/whisper-large-v3-mlx",
        "medium": "mlx-community/whisper-medium-mlx",
        "small": "mlx-community/whisper-small-mlx",
    }
    return alias.get(model, f"mlx-community/whisper-{model}-mlx")


def _run_mlx(req: dict[str, Any], language: str | None) -> dict[str, Any]:
    import mlx_whisper

    res = mlx_whisper.transcribe(  # type: ignore[attr-defined,unused-ignore]
        req["audio"],
        path_or_hf_repo=mlx_repo(req["model"]),
        language=language,
        condition_on_previous_text=False,
        verbose=False,
    )
    segs = [
        {"start": float(s["start"]), "text": s["text"].strip()}
        for s in res.get("segments", [])
        if s.get("text", "").strip()
    ]
    return {
        "segments": segs,
        "language": res.get("language") or req["lang"],
        "source": f"whisper-mlx/{req['model']}",
    }


def _run_faster(req: dict[str, Any], language: str | None) -> dict[str, Any]:
    from faster_whisper import WhisperModel

    model = WhisperModel(req["model"], device=req["device"], compute_type=req["compute"])
    seg_iter, info = model.transcribe(
        req["audio"],
        language=language,
        vad_filter=True,
        condition_on_previous_text=False,
        beam_size=5,
    )
    segs = [{"start": float(s.start), "text": s.text.strip()} for s in seg_iter if s.text.strip()]
    return {
        "segments": segs,
        "language": info.language,
        "source": f"whisper-faster/{req['model']}",
    }


TEST_HOOK_ENV = "MEDIASCRIBE_WHISPER_WORKER_TEST_HOOK"


def _run_fake(req: dict[str, Any], language: str | None) -> dict[str, Any]:
    """Test-only engine (enabled by TEST_HOOK_ENV=1): writes noise to fd 1, then a result."""
    os.write(1, b"NOISE-FROM-C-LIBRARY {not json}\n")
    print("noise from print")
    return {"segments": [{"start": 0.5, "text": "ok"}], "language": "pl", "source": "fake/x"}


def transcribe(req: dict[str, Any]) -> dict[str, Any]:
    lang = req.get("lang", "")
    language = None if lang in ("", "auto") else lang
    if req["engine"] == "mlx":
        return _run_mlx(req, language)
    if req["engine"] == "faster":
        return _run_faster(req, language)
    if req["engine"] == "fake" and os.environ.get(TEST_HOOK_ENV) == "1":
        return _run_fake(req, language)
    raise ValueError(f"unknown engine: {req['engine']!r}")


def main(stdin: TextIO | None = None, stdout: TextIO | None = None) -> int:
    """Read one request, write one JSON result to `stdout` (default: real stdout).

    sys.stdout is pointed at stderr while the engine runs so stray prints cannot
    corrupt the result.
    """
    stdin = stdin or sys.stdin
    out = stdout or sys.stdout
    req = json.loads(stdin.read())
    saved = sys.stdout
    sys.stdout = sys.stderr
    try:
        result = transcribe(req)
    finally:
        sys.stdout = saved
    out.write(json.dumps(result))
    out.flush()
    return 0


PARENT_POLL_S = 1.0


def _watch_parent(parent: int, poll_s: float = PARENT_POLL_S) -> None:
    """Exit as soon as the server that started us is gone.

    The worker leads its own session (so a timeout can kill its whole group),
    which also means it does not die with the server: when the server is killed
    the worker is re-parented and ``getppid()`` changes.
    """
    while True:
        time.sleep(poll_s)
        if os.getppid() != parent:
            os._exit(1)


def start_parent_watchdog(poll_s: float = PARENT_POLL_S) -> threading.Thread:
    thread = threading.Thread(
        target=_watch_parent,
        args=(os.getppid(), poll_s),
        name="mediascribe-parent-watchdog",
        daemon=True,
    )
    thread.start()
    return thread


def _entry() -> int:
    start_parent_watchdog()
    # Also silence C-level writes to fd 1: keep a private copy for the result.
    real = os.fdopen(os.dup(1), "w", encoding="utf-8")
    os.dup2(2, 1)
    return main(sys.stdin, real)


if __name__ == "__main__":
    sys.exit(_entry())
