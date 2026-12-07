"""Remote backend: OpenAI-compatible /v1/audio/transcriptions endpoint."""

import json
import subprocess
from collections.abc import Callable
from pathlib import Path
from typing import Any

import httpx

from ..errors import NotAvailableError, TimeoutExceededError
from ..logging_setup import logger
from .base import WhisperResult
from .local import kill_group, parse_segments

MAX_RESPONSE_BYTES = 20 * 1024 * 1024


def compress_opus(audio: Path) -> Path:
    """WAV -> Opus 16 kHz mono 24 kb/s, written next to the input (never in /tmp)."""
    out = audio.with_name(audio.stem + ".upload.opus")
    cmd = [
        "ffmpeg",
        "-y",
        "-nostdin",
        "-protocol_whitelist",
        "file,pipe",
        "-i",
        str(audio),
        "-ar",
        "16000",
        "-ac",
        "1",
        "-c:a",
        "libopus",
        "-b:a",
        "24k",
        str(out),
    ]
    try:
        proc = subprocess.Popen(
            cmd,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.PIPE,
            start_new_session=True,
        )
    except OSError:
        raise NotAvailableError("ffmpeg is required for remote transcription") from None
    try:
        _, stderr = proc.communicate(timeout=600)
    except subprocess.TimeoutExpired:
        kill_group(proc)
        proc.communicate()
        out.unlink(missing_ok=True)
        raise TimeoutExceededError("Audio compression timed out") from None
    if proc.returncode != 0:
        logger.error("ffmpeg compression failed: %s", stderr.decode(errors="replace")[-500:])
        out.unlink(missing_ok=True)
        raise NotAvailableError("Audio compression failed")
    return out


class RemoteBackend:
    """`transport` and `compress` are injectable so tests need no network or ffmpeg."""

    name: str = "remote"

    def __init__(
        self,
        url: str,
        model: str,
        token: str | None,
        transport: httpx.BaseTransport | None = None,
        compress: Callable[[Path], Path] | None = None,
    ) -> None:
        self.url = url.rstrip("/")
        self.model = model
        self._token = token
        self._transport = transport
        self._compress = compress or compress_opus

    def transcribe(self, audio: Path, lang: str, timeout_s: int) -> WhisperResult:
        upload = self._compress(audio)
        try:
            data = self._post(upload, lang, timeout_s)
        finally:
            if upload != audio:
                upload.unlink(missing_ok=True)
        try:
            return WhisperResult(
                segments=parse_segments(data.get("segments") or []),
                language=str(data.get("language") or lang),
                source=f"whisper-remote/{self.model}",
            )
        except (ValueError, KeyError, TypeError):
            raise NotAvailableError("Remote transcription returned an invalid response") from None

    def _post(self, upload: Path, lang: str, timeout_s: int) -> dict[str, Any]:
        form = {"model": self.model, "response_format": "verbose_json"}
        if lang not in ("", "auto"):
            form["language"] = lang
        headers = {"Authorization": f"Bearer {self._token}"} if self._token else {}
        try:
            with (
                upload.open("rb") as fh,
                httpx.Client(transport=self._transport, timeout=timeout_s) as client,
                client.stream(
                    "POST",
                    f"{self.url}/v1/audio/transcriptions",
                    data=form,
                    files={"file": (upload.name, fh)},
                    headers=headers,
                ) as resp,
            ):
                if resp.status_code != 200:
                    logger.error("remote whisper returned HTTP %s", resp.status_code)
                    raise NotAvailableError("Remote transcription failed")
                body = bytearray()
                for chunk in resp.iter_bytes():
                    body += chunk
                    if len(body) > MAX_RESPONSE_BYTES:
                        raise NotAvailableError("Remote transcription response is too large")
        except httpx.TimeoutException:
            raise TimeoutExceededError(
                f"Remote transcription exceeded the {timeout_s}s limit"
            ) from None
        except httpx.HTTPError as e:
            logger.error("remote whisper request failed: %s", type(e).__name__)
            raise NotAvailableError("Remote transcription failed") from None
        try:
            parsed = json.loads(bytes(body))
        except ValueError:
            raise NotAvailableError("Remote transcription returned an invalid response") from None
        if not isinstance(parsed, dict):
            raise NotAvailableError("Remote transcription returned an invalid response")
        return parsed
