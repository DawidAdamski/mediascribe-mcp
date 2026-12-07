"""Remote backend: OpenAI-compatible /v1/audio/transcriptions endpoint."""

import json
import re
import subprocess
from collections.abc import Callable
from pathlib import Path
from typing import Any

import httpx

from ..errors import NotAvailableError, TimeoutExceededError
from ..logging_setup import logger
from .base import WhisperResult
from .local import communicate_or_kill, parse_segments

MAX_RESPONSE_BYTES = 20 * 1024 * 1024
UNKNOWN_LANG = "und"

# OpenAI's verbose_json reports the language as an English name ("english");
# other compatible servers send ISO codes. Common Whisper languages only.
LANGUAGE_CODES = {
    "afrikaans": "af", "arabic": "ar", "bulgarian": "bg", "catalan": "ca",
    "chinese": "zh", "croatian": "hr", "czech": "cs", "danish": "da", "dutch": "nl",
    "english": "en", "estonian": "et", "finnish": "fi", "french": "fr", "german": "de",
    "greek": "el", "hebrew": "he", "hindi": "hi", "hungarian": "hu", "indonesian": "id",
    "italian": "it", "japanese": "ja", "korean": "ko", "latvian": "lv",
    "lithuanian": "lt", "malay": "ms", "norwegian": "no", "persian": "fa",
    "polish": "pl", "portuguese": "pt", "romanian": "ro", "russian": "ru",
    "serbian": "sr", "slovak": "sk", "slovenian": "sl", "spanish": "es",
    "swahili": "sw", "swedish": "sv", "tagalog": "tl", "thai": "th", "turkish": "tr",
    "ukrainian": "uk", "urdu": "ur", "vietnamese": "vi", "welsh": "cy",
}  # fmt: skip
_ISO_RE = re.compile(r"^[a-z]{2,3}(-[a-z0-9]{2,8}){0,2}$")


def language_code(value: object, requested: str) -> str:
    """ISO code for the language a remote server reported.

    Accepts ISO codes as they are and English names from the table above;
    anything else is ``und``. Without a reported language the request wins.
    """
    if not isinstance(value, str) or not value.strip():
        return requested if requested not in ("", "auto") else UNKNOWN_LANG
    name = value.strip().lower()
    if name in LANGUAGE_CODES:
        return LANGUAGE_CODES[name]
    if _ISO_RE.fullmatch(name):
        return name
    return UNKNOWN_LANG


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
        _, stderr = communicate_or_kill(proc, None, 600)
    except subprocess.TimeoutExpired:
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

    def transcribe(
        self, audio: Path, lang: str, timeout_s: int, model: str | None = None
    ) -> WhisperResult:
        """``model`` (already allowlisted by the caller) replaces the remote model name."""
        name = model or self.model
        upload = self._compress(audio)
        try:
            data = self._post(upload, lang, timeout_s, name)
        finally:
            if upload != audio:
                upload.unlink(missing_ok=True)
        try:
            return WhisperResult(
                segments=parse_segments(data.get("segments") or []),
                language=language_code(data.get("language"), lang),
                source=f"whisper-remote/{name}",
            )
        except (ValueError, KeyError, TypeError, AttributeError):
            raise NotAvailableError("Remote transcription returned an invalid response") from None

    def _post(self, upload: Path, lang: str, timeout_s: int, model: str) -> dict[str, Any]:
        form = {"model": model, "response_format": "verbose_json"}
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
