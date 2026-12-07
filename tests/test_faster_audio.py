"""Regression: faster-whisper must be able to decode audio with the locked PyAV."""

import math
import struct
import wave
from pathlib import Path

import pytest

audio = pytest.importorskip("faster_whisper.audio")


def test_decode_audio_with_locked_pyav(tmp_path: Path) -> None:
    wav = tmp_path / "tone.wav"
    with wave.open(str(wav), "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(16000)
        frames = b"".join(
            struct.pack("<h", int(8000 * math.sin(2 * math.pi * 440 * i / 16000)))
            for i in range(16000)
        )
        w.writeframes(frames)
    samples = audio.decode_audio(str(wav))
    assert len(samples) == 16000
