"""Whisper transcription backends and backend selection."""

import importlib.util

from ..config import Settings
from ..errors import ConfigError
from .base import WhisperBackend, WhisperResult
from .local import LocalBackend
from .remote import RemoteBackend

__all__ = ["WhisperBackend", "WhisperResult", "select_backend"]

_PACKAGES = {"mlx": "mlx_whisper", "faster": "faster_whisper"}


def _importable(name: str) -> bool:
    try:
        return importlib.util.find_spec(name) is not None
    except (ImportError, ValueError):
        return False


def _local(settings: Settings, engine: str) -> LocalBackend:
    assert engine in ("mlx", "faster")
    return LocalBackend(
        engine,  # type: ignore[arg-type]
        settings.whisper_model,
        settings.whisper_device,
        settings.resolved_whisper_compute,
    )


def _remote(settings: Settings) -> RemoteBackend | None:
    base = settings.whisper_remote_base
    if base is None:
        return None
    token = settings.whisper_remote_token
    return RemoteBackend(
        base,
        settings.whisper_remote_model,
        token.get_secret_value() if token else None,
    )


def select_backend(settings: Settings) -> WhisperBackend | None:
    choice = settings.whisper_backend
    if choice == "off":
        return None
    if choice in _PACKAGES:
        if not _importable(_PACKAGES[choice]):
            raise ConfigError(
                f"YTMCP_WHISPER_BACKEND={choice} requires the '{choice}' extra "
                f"(package {_PACKAGES[choice]} is not installed)"
            )
        return _local(settings, choice)
    if choice == "remote":
        backend = _remote(settings)
        if backend is None:
            raise ConfigError("YTMCP_WHISPER_BACKEND=remote requires YTMCP_WHISPER_REMOTE_URL")
        return backend
    for engine, pkg in _PACKAGES.items():
        if _importable(pkg):
            return _local(settings, engine)
    return _remote(settings)
