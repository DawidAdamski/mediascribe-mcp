"""Whisper transcription backends and backend selection."""

import importlib.util
from typing import Literal

from ..config import Settings
from ..errors import ConfigError
from .base import WhisperBackend, WhisperResult
from .local import LocalBackend
from .remote import RemoteBackend

__all__ = ["WhisperBackend", "WhisperResult", "allowed_models", "model_of", "select_backend"]

Engine = Literal["mlx", "faster"]
_PACKAGES: dict[Engine, str] = {"mlx": "mlx_whisper", "faster": "faster_whisper"}


def _importable(name: str) -> bool:
    try:
        return importlib.util.find_spec(name) is not None
    except (ImportError, ValueError):
        return False


def _local(settings: Settings, engine: Engine) -> LocalBackend:
    return LocalBackend(
        engine,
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
    if choice == "mlx" or choice == "faster":
        if not _importable(_PACKAGES[choice]):
            raise ConfigError(
                f"MEDIASCRIBE_WHISPER_BACKEND={choice} requires the '{choice}' extra "
                f"(package {_PACKAGES[choice]} is not installed)"
            )
        return _local(settings, choice)
    if choice == "remote":
        backend = _remote(settings)
        if backend is None:
            raise ConfigError(
                "MEDIASCRIBE_WHISPER_BACKEND=remote requires MEDIASCRIBE_WHISPER_REMOTE_URL"
            )
        return backend
    for engine, pkg in _PACKAGES.items():
        if _importable(pkg):
            return _local(settings, engine)
    return _remote(settings)


def allowed_models(settings: Settings, backend: WhisperBackend | None) -> list[str]:
    """Models a client may request: the backend's default model first, then
    ``MEDIASCRIBE_WHISPER_MODELS``. For the remote backend the default is
    ``MEDIASCRIBE_WHISPER_REMOTE_MODEL``. Empty without a backend."""
    if backend is None:
        return []
    return list(dict.fromkeys([backend.model, *settings.whisper_models]))


def model_of(source: str) -> str | None:
    """Model recorded in a Whisper ``source`` ("whisper-faster/small" -> "small")."""
    if not source.startswith("whisper-") or "/" not in source:
        return None
    return source.split("/", 1)[1]
