"""Shared types for whisper backends."""

from dataclasses import dataclass
from pathlib import Path
from typing import Protocol

from ..captions import Segment


@dataclass
class WhisperResult:
    segments: list[Segment]
    language: str
    source: str  # "whisper-<engine>/<model>", e.g. "whisper-mlx/large-v3-turbo"


class WhisperBackend(Protocol):
    name: str
    model: str  # default model; requests may pick another allowed one

    def transcribe(
        self, audio: Path, lang: str, timeout_s: int, model: str | None = None
    ) -> WhisperResult: ...
