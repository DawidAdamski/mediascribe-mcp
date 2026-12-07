"""Shared types for whisper backends."""

from dataclasses import dataclass
from pathlib import Path
from typing import Protocol

from ..captions import Segment


@dataclass
class WhisperResult:
    segments: list[Segment]
    language: str
    source: str  # e.g. "whisper-mlx/large-v3-turbo"


class WhisperBackend(Protocol):
    name: str

    def transcribe(self, audio: Path, lang: str, timeout_s: int) -> WhisperResult: ...
