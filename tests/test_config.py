import logging
import os
from pathlib import Path

import platformdirs
import pytest
from pydantic import ValidationError

from mediascribe_mcp.config import load_settings, parse_cookies_from_browser
from mediascribe_mcp.errors import ConfigError, UserFacingError
from mediascribe_mcp.templating import make_environment

TOKEN = "a" * 40


def test_defaults() -> None:
    s = load_settings({})
    assert s.transport == "stdio"
    assert s.host == "127.0.0.1"
    assert s.port == 8000
    assert s.auth_token is None
    assert s.auth_token_file is None
    assert s.allowed_origins == []
    assert s.notes_dir is None
    assert s.note_template is None
    assert s.note_default_tags == ["youtube"]
    assert s.media_dirs == []
    assert s.whisper_backend == "auto"
    assert s.whisper_device == "auto"
    assert s.whisper_compute is None
    assert s.resolved_whisper_compute == "int8"
    assert s.whisper_model == "large-v3-turbo"
    assert s.whisper_remote_url is None
    assert s.whisper_remote_base is None
    assert s.whisper_remote_model == "whisper-1"
    assert s.whisper_remote_token is None
    assert s.whisper_timeout_min == 120
    assert s.ytdlp_cookies_file is None
    assert s.ytdlp_cookies_from_browser is None
    assert s.max_duration_min == 240
    assert s.playlist_limit == 25
    assert s.playlist_max == 100
    assert s.playlist_max_whisper_min == 300
    assert s.max_concurrent_jobs == 1
    assert s.max_active_jobs == 10
    assert s.rate_limit_per_min == 300
    assert s.max_request_bytes == 1048576
    assert s.cache_dir == Path(platformdirs.user_cache_dir("mediascribe-mcp"))
    assert s.cache_max_mb == 500
    assert s.cache_ttl_days == 30
    assert s.cache_max_entries == 2000
    assert s.log_level == "info"
    assert s.in_container is False


def test_compute_resolution() -> None:
    assert load_settings({"MEDIASCRIBE_WHISPER_DEVICE": "cpu"}).resolved_whisper_compute == "int8"
    assert (
        load_settings({"MEDIASCRIBE_WHISPER_DEVICE": "cuda"}).resolved_whisper_compute == "float16"
    )
    s = load_settings(
        {"MEDIASCRIBE_WHISPER_DEVICE": "cuda", "MEDIASCRIBE_WHISPER_COMPUTE": "int8_float16"}
    )
    assert s.resolved_whisper_compute == "int8_float16"


def test_isolated_from_os_environ(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("MEDIASCRIBE_PORT", "9999")
    assert load_settings({}).port == 8000


def test_none_reads_os_environ(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("MEDIASCRIBE_PORT", "9999")
    assert load_settings().port == 9999


def test_frozen() -> None:
    s = load_settings({})
    with pytest.raises(ValidationError):
        s.transport = "http"  # type: ignore[misc]


def test_override_validated() -> None:
    with pytest.raises(ConfigError, match="MEDIASCRIBE_AUTH_TOKEN"):
        load_settings({}, overrides={"TRANSPORT": "http"})


def test_override_wins() -> None:
    assert load_settings({"MEDIASCRIBE_PORT": "1"}, overrides={"PORT": "2"}).port == 2


def test_invalid_value_is_config_error() -> None:
    with pytest.raises(ConfigError):
        load_settings({"MEDIASCRIBE_PORT": "abc"})


@pytest.mark.parametrize("bad", ["a" * 31, "a" * 257, "a" * 31 + " ", "ą" * 40])
def test_token_rules_reject(bad: str) -> None:
    with pytest.raises(ConfigError):
        load_settings({"MEDIASCRIBE_TRANSPORT": "http", "MEDIASCRIBE_AUTH_TOKEN": bad})


def test_token_ok() -> None:
    s = load_settings({"MEDIASCRIBE_TRANSPORT": "http", "MEDIASCRIBE_AUTH_TOKEN": TOKEN})
    assert s.auth_token is not None
    assert s.auth_token.get_secret_value() == TOKEN


def test_token_file(tmp_path: Path) -> None:
    f = tmp_path / "token"
    f.write_text(TOKEN + "\n")
    s = load_settings({"MEDIASCRIBE_TRANSPORT": "http", "MEDIASCRIBE_AUTH_TOKEN_FILE": str(f)})
    assert s.auth_token is not None
    assert s.auth_token.get_secret_value() == TOKEN
    with pytest.raises(ConfigError):
        load_settings(
            {
                "MEDIASCRIBE_TRANSPORT": "http",
                "MEDIASCRIBE_AUTH_TOKEN_FILE": str(f),
                "MEDIASCRIBE_AUTH_TOKEN": TOKEN,
            }
        )


def test_token_file_missing(tmp_path: Path) -> None:
    with pytest.raises(ConfigError):
        load_settings({"MEDIASCRIBE_AUTH_TOKEN_FILE": str(tmp_path / "nope")})


def test_media_dirs_parsing() -> None:
    s = load_settings({"MEDIASCRIBE_MEDIA_DIRS": "~/a" + os.pathsep + "/b"})
    assert s.media_dirs == [Path.home() / "a", Path("/b")]


def test_list_parsing_commas() -> None:
    s = load_settings(
        {
            "MEDIASCRIBE_ALLOWED_ORIGINS": "https://a.example, https://b.example",
            "MEDIASCRIBE_NOTE_DEFAULT_TAGS": "x,y",
        }
    )
    assert s.allowed_origins == ["https://a.example", "https://b.example"]
    assert s.note_default_tags == ["x", "y"]


def test_media_dirs_dropped_over_http(caplog: pytest.LogCaptureFixture) -> None:
    with caplog.at_level(logging.WARNING, logger="mediascribe_mcp"):
        s = load_settings(
            {
                "MEDIASCRIBE_TRANSPORT": "http",
                "MEDIASCRIBE_AUTH_TOKEN": TOKEN,
                "MEDIASCRIBE_MEDIA_DIRS": "/b",
            }
        )
    assert s.media_dirs == []
    assert "media_dirs" in caplog.text


def test_playlist_limit_above_max() -> None:
    with pytest.raises(ConfigError):
        load_settings({"MEDIASCRIBE_PLAYLIST_LIMIT": "50", "MEDIASCRIBE_PLAYLIST_MAX": "10"})


def test_remote_requires_url() -> None:
    with pytest.raises(ConfigError):
        load_settings({"MEDIASCRIBE_WHISPER_BACKEND": "remote"})


def test_remote_plain_http_rejected() -> None:
    base = {"MEDIASCRIBE_WHISPER_BACKEND": "remote"}
    with pytest.raises(ConfigError):
        load_settings({**base, "MEDIASCRIBE_WHISPER_REMOTE_URL": "http://example.com"})
    s = load_settings({**base, "MEDIASCRIBE_WHISPER_REMOTE_URL": "http://127.0.0.1:9000"})
    assert s.whisper_remote_url is not None
    load_settings({**base, "MEDIASCRIBE_WHISPER_REMOTE_URL": "https://example.com"})


def test_remote_base_strips_trailing_slash() -> None:
    s = load_settings({"MEDIASCRIBE_WHISPER_REMOTE_URL": "https://example.com/v1/"})
    assert s.whisper_remote_base == "https://example.com/v1"
    s = load_settings({"MEDIASCRIBE_WHISPER_REMOTE_URL": "https://example.com"})
    assert s.whisper_remote_base == "https://example.com"


def test_notes_dir_must_exist(tmp_path: Path) -> None:
    with pytest.raises(ConfigError):
        load_settings({"MEDIASCRIBE_NOTES_DIR": str(tmp_path / "missing")})
    assert load_settings({"MEDIASCRIBE_NOTES_DIR": str(tmp_path)}).notes_dir == tmp_path


def test_bad_template_rejected(tmp_path: Path) -> None:
    f = tmp_path / "t.md"
    f.write_text("{% if %}broken")
    with pytest.raises(ConfigError):
        load_settings({"MEDIASCRIBE_NOTE_TEMPLATE": str(f)})
    with pytest.raises(ConfigError):
        load_settings({"MEDIASCRIBE_NOTE_TEMPLATE": str(tmp_path / "missing.md")})


def test_template_with_yaml_str_filter_passes(tmp_path: Path) -> None:
    f = tmp_path / "t.md"
    f.write_text("title: {{ title | yaml_str }}\n")
    assert load_settings({"MEDIASCRIBE_NOTE_TEMPLATE": str(f)}).note_template == f
    out = make_environment().from_string("{{ t | yaml_str }}").render(t='a "ż"')
    assert out == '"a \\"ż\\""'


def test_user_facing_error_codes() -> None:
    e = UserFacingError("boom")
    assert e.code == "error"
    assert str(e) == "boom"


def test_error_message_does_not_leak_input() -> None:
    with pytest.raises(ConfigError) as ei:
        load_settings({"MEDIASCRIBE_WHISPER_REMOTE_URL": "ht!tp://user:s3cretpass@"})
    assert "s3cretpass" not in str(ei.value)
    assert "WHISPER_REMOTE_URL" in str(ei.value)


def test_empty_env_values_count_as_unset() -> None:
    s = load_settings({"MEDIASCRIBE_NOTES_DIR": "", "MEDIASCRIBE_PORT": ""})
    assert s.notes_dir is None
    assert s.port == 8000


@pytest.mark.parametrize(
    ("key", "value"),
    [
        ("PORT", "0"),
        ("PORT", "65536"),
        ("WHISPER_TIMEOUT_MIN", "0"),
        ("MAX_DURATION_MIN", "0"),
        ("PLAYLIST_LIMIT", "0"),
        ("PLAYLIST_MAX", "0"),
        ("PLAYLIST_MAX_WHISPER_MIN", "-1"),
        ("MAX_CONCURRENT_JOBS", "0"),
        ("MAX_ACTIVE_JOBS", "0"),
        ("RATE_LIMIT_PER_MIN", "0"),
        ("MAX_REQUEST_BYTES", "0"),
        ("CACHE_MAX_MB", "0"),
        ("CACHE_TTL_DAYS", "-5"),
    ],
)
def test_numeric_bounds(key: str, value: str) -> None:
    with pytest.raises(ConfigError, match=f"MEDIASCRIBE_{key}"):
        load_settings({f"MEDIASCRIBE_{key}": value})


def test_numeric_bounds_accept_edges() -> None:
    s = load_settings(
        {
            "MEDIASCRIBE_PORT": "65535",
            "MEDIASCRIBE_PLAYLIST_MAX_WHISPER_MIN": "0",
            "MEDIASCRIBE_PLAYLIST_LIMIT": "1",
        }
    )
    assert (s.port, s.playlist_max_whisper_min, s.playlist_limit) == (65535, 0, 1)


def test_cookies_from_browser_stdio() -> None:
    s = load_settings({"MEDIASCRIBE_YTDLP_COOKIES_FROM_BROWSER": "firefox:Profile 1"})
    assert s.ytdlp_cookies_from_browser == "firefox:Profile 1"
    assert parse_cookies_from_browser("chrome+GNOMEKEYRING:Default::none") == (
        "chrome",
        "Default",
        "GNOMEKEYRING",
        "none",
    )
    assert parse_cookies_from_browser("Chrome") == ("chrome", None, None, None)


@pytest.mark.parametrize("spec", ["netscape", "chrome+nokeyring", "/etc/passwd"])
def test_cookies_from_browser_invalid(spec: str) -> None:
    with pytest.raises(ConfigError, match="COOKIES_FROM_BROWSER"):
        load_settings({"MEDIASCRIBE_YTDLP_COOKIES_FROM_BROWSER": spec})


def test_cookies_from_browser_fallback(monkeypatch: pytest.MonkeyPatch) -> None:
    import yt_dlp

    monkeypatch.delattr(yt_dlp, "parse_options")
    assert parse_cookies_from_browser("safari") == ("safari", None, None, None)
    assert parse_cookies_from_browser("chrome:Profile 2") == ("chrome", "Profile 2", None, None)
    for bad in ("netscape", "chrome+GNOMEKEYRING", "chrome::container", "chrome:a:b"):
        with pytest.raises(ConfigError, match="BROWSER"):
            parse_cookies_from_browser(bad)


def test_cookies_from_browser_and_file_exclusive(tmp_path: Path) -> None:
    with pytest.raises(ConfigError, match="only one"):
        load_settings(
            {
                "MEDIASCRIBE_YTDLP_COOKIES_FROM_BROWSER": "chrome",
                "MEDIASCRIBE_YTDLP_COOKIES_FILE": str(tmp_path / "c.txt"),
            }
        )


@pytest.mark.parametrize(
    "env",
    [
        {"MEDIASCRIBE_TRANSPORT": "http", "MEDIASCRIBE_AUTH_TOKEN": TOKEN},
        {"MEDIASCRIBE_IN_CONTAINER": "true"},
    ],
)
def test_cookies_from_browser_local_only(env: dict[str, str]) -> None:
    with pytest.raises(ConfigError, match="local stdio"):
        load_settings({**env, "MEDIASCRIBE_YTDLP_COOKIES_FROM_BROWSER": "chrome"})


def test_whisper_models_list() -> None:
    assert load_settings({}).whisper_models == []
    s = load_settings({"MEDIASCRIBE_WHISPER_MODELS": "small, medium,,small,org/whisper-x"})
    assert s.whisper_models == ["small", "medium", "org/whisper-x"]


@pytest.mark.parametrize("bad", ["a b", "../x", "a/../b", "-x", "x" * 201])
def test_whisper_models_invalid(bad: str) -> None:
    with pytest.raises(ConfigError, match="WHISPER_MODELS"):
        load_settings({"MEDIASCRIBE_WHISPER_MODELS": bad})
