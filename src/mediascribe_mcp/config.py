"""Environment-driven settings (prefix MEDIASCRIBE_), validated once at startup."""

import ipaddress
import os
import re
from collections.abc import Mapping
from contextvars import ContextVar
from pathlib import Path
from typing import Annotated, Any, Literal

import platformdirs
from pydantic import (
    Field,
    HttpUrl,
    SecretStr,
    ValidationError,
    field_validator,
)
from pydantic_settings import (
    BaseSettings,
    EnvSettingsSource,
    NoDecode,
    PydanticBaseSettingsSource,
    SettingsConfigDict,
)

from .errors import ConfigError
from .logging_setup import logger
from .templating import make_environment

ENV_PREFIX = "MEDIASCRIBE_"
# Model names and Hugging Face repo ids ("org/name"); also bounds the tools' `model`
# (no look-around: pydantic-core's regex engine does not support it).
MODEL_NAME_PATTERN = r"^[A-Za-z0-9][A-Za-z0-9._/-]{0,199}$"
MODEL_NAME_RE = re.compile(MODEL_NAME_PATTERN)
_ENV_MAP: ContextVar[Mapping[str, str]] = ContextVar("_ENV_MAP")


def _split(value: Any, sep: str) -> Any:
    if isinstance(value, str):
        return [p.strip() for p in value.split(sep) if p.strip()]
    return value


class _MapSource(EnvSettingsSource):
    """Env source reading from the supplied mapping instead of os.environ."""

    def __init__(self, settings_cls: type[BaseSettings], env: Mapping[str, str]) -> None:
        self._map = env
        super().__init__(settings_cls)

    def _load_env_vars(self) -> Mapping[str, str | None]:
        return {k.lower(): v for k, v in self._map.items() if v != ""}


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_prefix=ENV_PREFIX, frozen=True, extra="ignore", env_ignore_empty=True
    )

    transport: Literal["stdio", "http"] = "stdio"
    host: str = "127.0.0.1"
    port: int = Field(default=8000, ge=1, le=65535)
    auth_token: SecretStr | None = None
    auth_token_file: Path | None = None
    allowed_origins: Annotated[list[str], NoDecode] = Field(default_factory=list)

    notes_dir: Path | None = None
    note_template: Path | None = None
    note_default_tags: Annotated[list[str], NoDecode] = Field(default_factory=lambda: ["youtube"])
    media_dirs: Annotated[list[Path], NoDecode] = Field(default_factory=list)

    whisper_backend: Literal["auto", "mlx", "faster", "remote", "off"] = "auto"
    whisper_model: str = "large-v3-turbo"
    # Extra models a client may pick per request (besides the default model).
    whisper_models: Annotated[list[str], NoDecode] = Field(default_factory=list)
    whisper_device: Literal["auto", "cpu", "cuda"] = "auto"
    whisper_compute: str | None = None
    whisper_remote_url: HttpUrl | None = None
    whisper_remote_model: str = "whisper-1"
    whisper_remote_token: SecretStr | None = None
    whisper_timeout_min: int = Field(default=120, ge=1)

    ytdlp_cookies_file: Path | None = None
    # yt-dlp's BROWSER[+KEYRING][:PROFILE][::CONTAINER]; local stdio only.
    ytdlp_cookies_from_browser: str | None = None
    max_duration_min: int = Field(default=240, ge=1)
    playlist_limit: int = Field(default=25, ge=1)
    playlist_max: int = Field(default=100, ge=1)
    # 0 = playlists only with mode="captions".
    playlist_max_whisper_min: int = Field(default=300, ge=0)
    max_concurrent_jobs: int = Field(default=1, ge=1)
    max_active_jobs: int = Field(default=10, ge=1)
    rate_limit_per_min: int = Field(default=300, ge=1)
    max_request_bytes: int = Field(default=1048576, ge=1)

    cache_dir: Path = Field(
        default_factory=lambda: Path(platformdirs.user_cache_dir("mediascribe-mcp"))
    )
    cache_max_mb: int = Field(default=500, ge=1)
    cache_ttl_days: int = Field(default=30, ge=1)
    cache_max_entries: int = Field(default=2000, ge=1)
    log_level: Literal["debug", "info", "warning", "error"] = "info"
    in_container: bool = False

    @classmethod
    def settings_customise_sources(
        cls,
        settings_cls: type[BaseSettings],
        init_settings: PydanticBaseSettingsSource,
        env_settings: PydanticBaseSettingsSource,
        dotenv_settings: PydanticBaseSettingsSource,
        file_secret_settings: PydanticBaseSettingsSource,
    ) -> tuple[PydanticBaseSettingsSource, ...]:
        # Only the explicitly supplied mapping; os.environ is not consulted here.
        return (_MapSource(settings_cls, _ENV_MAP.get(os.environ)),)

    @field_validator("allowed_origins", "note_default_tags", "whisper_models", mode="before")
    @classmethod
    def _split_commas(cls, v: Any) -> Any:
        return _split(v, ",")

    @field_validator("whisper_models", mode="after")
    @classmethod
    def _check_models(cls, v: list[str]) -> list[str]:
        for name in v:
            if not MODEL_NAME_RE.fullmatch(name) or ".." in name:
                raise ValueError(f"invalid model name {name!r}")
        return list(dict.fromkeys(v))

    @field_validator("media_dirs", mode="before")
    @classmethod
    def _split_pathsep(cls, v: Any) -> Any:
        return _split(v, os.pathsep)

    @field_validator(
        "auth_token_file",
        "notes_dir",
        "note_template",
        "ytdlp_cookies_file",
        "cache_dir",
        mode="after",
    )
    @classmethod
    def _expand_path(cls, v: Path | None) -> Path | None:
        return v.expanduser() if v is not None else None

    @field_validator("media_dirs", mode="after")
    @classmethod
    def _expand_paths(cls, v: list[Path]) -> list[Path]:
        return [p.expanduser() for p in v]

    @property
    def whisper_remote_base(self) -> str | None:
        """Remote whisper URL without a trailing slash, ready for path joining."""
        if self.whisper_remote_url is None:
            return None
        return str(self.whisper_remote_url).rstrip("/")

    @property
    def resolved_whisper_compute(self) -> str:
        if self.whisper_compute:
            return self.whisper_compute
        return "float16" if self.whisper_device == "cuda" else "int8"


BrowserSpec = tuple[str, str | None, str | None, str | None]
# Used only when yt-dlp's own option parser is unavailable.
_FALLBACK_BROWSERS = frozenset(
    {"brave", "chrome", "chromium", "edge", "firefox", "opera", "safari", "vivaldi", "whale"}
)
_FALLBACK_BROWSER_RE = re.compile(r"^(?P<name>[A-Za-z]+)(?::(?P<profile>[^:]+))?$")


def _parse_browser_fallback(spec: str) -> BrowserSpec:
    m = _FALLBACK_BROWSER_RE.fullmatch(spec.strip())
    if m is None or m.group("name").lower() not in _FALLBACK_BROWSERS:
        raise ConfigError(
            "MEDIASCRIBE_YTDLP_COOKIES_FROM_BROWSER must be BROWSER[:PROFILE] with BROWSER one "
            f"of: {', '.join(sorted(_FALLBACK_BROWSERS))}"
        )
    return (m.group("name").lower(), m.group("profile"), None, None)


def parse_cookies_from_browser(spec: str) -> BrowserSpec:
    """yt-dlp's ``cookiesfrombrowser`` tuple (browser, profile, keyring, container).

    Parsed by yt-dlp itself (same syntax and validation as ``--cookies-from-browser``);
    a strict ``browser[:profile]`` regex is the fallback if that API is missing.
    """
    try:
        import yt_dlp

        parse = yt_dlp.parse_options
    except (ImportError, AttributeError):
        return _parse_browser_fallback(spec)
    try:
        parsed = parse(["--ignore-config", "--cookies-from-browser", spec])
    except (Exception, SystemExit) as e:
        lines = [ln for ln in str(e).splitlines() if "error:" in ln]
        detail = lines[-1].split("error:", 1)[1].strip() if lines else "invalid value"
        raise ConfigError(f"MEDIASCRIBE_YTDLP_COOKIES_FROM_BROWSER: {detail}") from None
    value = parsed.ydl_opts.get("cookiesfrombrowser")
    if not isinstance(value, tuple) or len(value) != 4:
        raise ConfigError("MEDIASCRIBE_YTDLP_COOKIES_FROM_BROWSER: invalid value")
    return (str(value[0]), value[1], value[2], value[3])


def _validate_token(token: str) -> None:
    if not (32 <= len(token) <= 256):
        raise ConfigError("MEDIASCRIBE_AUTH_TOKEN must be 32-256 characters long")
    if not all(33 <= ord(c) <= 126 for c in token):
        raise ConfigError("MEDIASCRIBE_AUTH_TOKEN must be printable ASCII without whitespace")


def _is_loopback(host: str | None) -> bool:
    if not host:
        return False
    if host == "localhost":
        return True
    try:
        return ipaddress.ip_address(host.strip("[]")).is_loopback
    except ValueError:
        return False


def _validate(s: Settings) -> None:  # noqa: C901 - flat list of independent setting checks
    if s.transport == "http":
        if s.auth_token is None:
            raise ConfigError(
                "HTTP transport requires MEDIASCRIBE_AUTH_TOKEN or MEDIASCRIBE_AUTH_TOKEN_FILE"
            )
    if s.auth_token is not None:
        _validate_token(s.auth_token.get_secret_value())
    if s.playlist_limit > s.playlist_max:
        raise ConfigError("MEDIASCRIBE_PLAYLIST_LIMIT must not exceed MEDIASCRIBE_PLAYLIST_MAX")
    if s.whisper_backend == "remote" and s.whisper_remote_url is None:
        raise ConfigError(
            "MEDIASCRIBE_WHISPER_BACKEND=remote requires MEDIASCRIBE_WHISPER_REMOTE_URL"
        )
    url = s.whisper_remote_url
    if url is not None and url.scheme == "http" and not _is_loopback(url.host):
        raise ConfigError(
            "MEDIASCRIBE_WHISPER_REMOTE_URL must use https unless the host is loopback"
        )
    if s.ytdlp_cookies_from_browser is not None:
        if s.ytdlp_cookies_file is not None:
            raise ConfigError(
                "Set only one of MEDIASCRIBE_YTDLP_COOKIES_FILE and "
                "MEDIASCRIBE_YTDLP_COOKIES_FROM_BROWSER"
            )
        if s.transport == "http" or s.in_container:
            raise ConfigError(
                "MEDIASCRIBE_YTDLP_COOKIES_FROM_BROWSER is only for a local stdio server: a "
                "network-exposed server or a container must not use the operator's browser "
                "cookies. Use MEDIASCRIBE_YTDLP_COOKIES_FILE with a separate account instead"
            )
        parse_cookies_from_browser(s.ytdlp_cookies_from_browser)
    if s.notes_dir is not None and not s.notes_dir.is_dir():
        raise ConfigError(
            f"MEDIASCRIBE_NOTES_DIR does not exist or is not a directory: {s.notes_dir}"
        )
    if s.note_template is not None:
        try:
            make_environment().from_string(s.note_template.read_text(encoding="utf-8"))
        except OSError as e:
            raise ConfigError(f"MEDIASCRIBE_NOTE_TEMPLATE is not readable: {e}") from e
        except Exception as e:  # jinja2 TemplateSyntaxError and friends
            raise ConfigError(f"MEDIASCRIBE_NOTE_TEMPLATE does not compile: {e}") from e


def load_settings(
    env: Mapping[str, str] | None = None,
    overrides: Mapping[str, str] | None = None,
) -> Settings:
    """Build validated Settings from `env` only (None = os.environ).

    `overrides` use unprefixed keys (e.g. from the CLI) and win over `env`;
    they are merged before validation.
    """
    merged: dict[str, str] = dict(os.environ if env is None else env)
    for key, value in (overrides or {}).items():
        merged[ENV_PREFIX + key.upper()] = value

    token_file = merged.get(ENV_PREFIX + "AUTH_TOKEN_FILE")
    if token_file:
        if merged.get(ENV_PREFIX + "AUTH_TOKEN"):
            raise ConfigError(
                "Set only one of MEDIASCRIBE_AUTH_TOKEN and MEDIASCRIBE_AUTH_TOKEN_FILE"
            )
        try:
            merged[ENV_PREFIX + "AUTH_TOKEN"] = (
                Path(token_file).expanduser().read_text(encoding="utf-8").strip("\r\n")
            )
        except OSError as e:
            raise ConfigError(f"MEDIASCRIBE_AUTH_TOKEN_FILE is not readable: {e}") from e

    reset = _ENV_MAP.set(merged)
    try:
        settings = Settings()
    except ValidationError as e:
        # Only loc + msg: pydantic's input_value could contain credentials.
        details = "; ".join(
            f"{ENV_PREFIX}{'.'.join(str(p) for p in err['loc']).upper()}: {err['msg']}"
            for err in e.errors(include_input=False, include_url=False)
        )
        raise ConfigError(f"Invalid configuration: {details}") from None
    finally:
        _ENV_MAP.reset(reset)

    _validate(settings)

    if settings.transport == "http" and settings.media_dirs:
        logger.warning("media_dirs is ignored with the http transport; local files are disabled")
        settings = settings.model_copy(update={"media_dirs": []})
    return settings
